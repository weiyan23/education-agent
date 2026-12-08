"""Turn committed grades into version-bound recommendation jobs."""
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException
from recommendation_input import freeze_grade_registration
from research_adapter import AdapterError
from src.education import business as b
from src.education import recommendation_import as ri
from src.education.security import Actor, require_current_actor


async def register_grade(db, event, budget, input_store, *, allow_demo=False):
    org, course, student = event['org_id'], event['course_id'], event['payload']['student_id']
    principal = await b.one(db, "SELECT id FROM ea.principal WHERE org_id=:org AND user_id=:student AND kind='human'",
                            org=org, student=student)
    if not principal:
        raise AdapterError('STUDENT_NOT_AVAILABLE')
    actor = await require_current_actor(db, Actor(str(principal['id']), student, org, 'student', '', '', '', ()))
    profile = await ri.current_profile(db, actor, course, student)
    if not profile or str(profile['id']) != str(event['aggregate_id']):
        raise AdapterError('STALE_PROFILE')
    if profile['provenance'] not in ({'real', 'demo'} if allow_demo else {'real'}):
        raise AdapterError('GRADE_PROVENANCE_NOT_AUTHORIZED')
    records, live = await ri.evidence_scope(db, profile)
    ids = {eid for group in records.values() for eid in group}
    if not ids or ids != set(live):
        raise AdapterError('STALE_EVIDENCE')

    rules = await b.current_policy(db, actor, course)
    if budget > Decimal(str(rules['maximum_task_budget'])):
        raise AdapterError('POLICY_BUDGET_EXCEEDED')
    points = await b.rows(db, """SELECT DISTINCT ON (code) code,label FROM ea.knowledge_point
        WHERE org_id=:org AND course_id=:course ORDER BY code,version DESC""", org=org, course=course)
    concepts = {point['code']: point['label'] for point in points}
    rows = await b.rows(db, """SELECT e.id,e.grade_revision_id,e.judgment_source,e.provenance,e.summary,k.code,rv.resource_id
        FROM ea.evidence_event e JOIN ea.knowledge_point k ON k.id=e.knowledge_point_id
        JOIN ea.grade_revision g ON g.id=e.grade_revision_id JOIN ea.submission s ON s.id=g.submission_id
        JOIN ea.attempt a ON a.id=s.attempt_id JOIN ea.resource_version rv ON rv.id=a.resource_version_id
        WHERE e.org_id=:org AND e.course_id=:course AND e.student_id=:student
          AND e.source_type='effective_grade' AND e.id=ANY(CAST(:ids AS uuid[]))
        ORDER BY e.observed_at,e.id""", org=org, course=course, student=student, ids=sorted(ids))
    if {str(row['id']) for row in rows} != ids or any(row['provenance'] != profile['provenance'] for row in rows):
        raise AdapterError('GRADE_PROVENANCE_NOT_AUTHORIZED')
    evidence = []
    for row in rows:
        summary = row['summary']
        record = dict(record_id=str(row['id']), student_id=str(student), concept_id=row['code'],
                      problem_id=str(row['resource_id']), grade_revision_id=str(row['grade_revision_id']),
                      judgment_source=row['judgment_source'], score=summary.get('score'),
                      maximum_score=summary.get('maximum_score'))
        if summary.get('item_scores'):
            record['item_scores'] = summary['item_scores']
        evidence.append(record)
    refs = freeze_grade_registration(input_store, profile, concepts, evidence)
    refs['budget_limit'] = format(budget.normalize(), 'f')
    if profile['provenance'] == 'demo':
        refs['demo_grade_authorized'] = True
    job = str(uuid4())
    await b.execute(db, """INSERT INTO ea.task_run(id,org_id,course_id,requested_by,operation,idempotency_key,
        input_hash,input_refs,max_attempts,budget_limit) VALUES(:id,:org,:course,:actor,'recommend',:key,
        :hash,CAST(:refs AS jsonb),1,:budget)""", id=job, org=org, course=course, actor=actor.principal_id,
        key='auto-grade:'+str(profile['id']), hash=b.digest(refs), refs=b.canonical(refs), budget=budget)
    return job


async def next_grade_job(sessions, budget, input_store, *, allow_demo=False):
    """Find interrupted queued work or consume one event in the same transaction as its job."""
    async with sessions() as db:
        queued = await b.one(db, """SELECT id FROM ea.task_run WHERE operation='recommend' AND status='queued'
            AND idempotency_key LIKE 'auto-grade:%' AND not_before<=now() AND budget_limit<=:budget
            AND (input_refs->>'provenance'='real' OR :allow_demo)
            ORDER BY created_at,id LIMIT 1""", budget=budget, allow_demo=allow_demo)
        if queued:
            return queued['id']
        event = await b.one(db, """SELECT * FROM ea.outbox_event WHERE event_type='recommendation.grade_ready'
            AND published_at IS NULL AND dead_letter_at IS NULL AND available_at<=now()
            AND (payload->>'provenance'='real' OR (:allow_demo AND payload->>'provenance'='demo'))
            ORDER BY created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED""", allow_demo=allow_demo)
        if not event:
            return None
        try:
            job = await register_grade(db, event, budget, input_store, allow_demo=allow_demo)
        except HTTPException as exc:
            if exc.status_code >= 500:
                raise
            job = None
        except AdapterError:
            job = None
        if job is None:
            await b.execute(db, 'UPDATE ea.outbox_event SET dead_letter_at=now(),delivery_attempts=delivery_attempts+1 WHERE id=:id', id=event['id'])
        else:
            await b.execute(db, 'UPDATE ea.outbox_event SET published_at=now(),delivery_attempts=delivery_attempts+1 WHERE id=:id', id=event['id'])
        await db.commit()
        return job
