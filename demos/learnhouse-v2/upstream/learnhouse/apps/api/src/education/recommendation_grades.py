"""Turn committed grades into version-bound recommendation jobs."""
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException
from recommendation_input import freeze_grade_registration
from research_adapter import AdapterError
from src.education import business as b
from src.education import recommendation_import as ri
from src.education.security import Actor, require_current_actor

PROFILE_READY_EVENT = 'recommendation.profile_ready'


# 根据画像完成事件恢复学生身份，并复用现有课程和本人权限校验。
async def _student_actor(db, org, student):
    principal = await b.one(
        db,
        "SELECT id FROM ea.principal WHERE org_id=:org AND user_id=:student AND kind='human'",
        org=org,
        student=student,
    )
    if not principal:
        raise AdapterError('STUDENT_NOT_AVAILABLE')
    identity = Actor(str(principal['id']), student, org, 'student', '', '', '', ())
    return await require_current_actor(db, identity)


# 复核自动推荐预算，防止事件消费者绕过课程策略上限。
async def _check_budget(db, actor, course, budget):
    rules = await b.current_policy(db, actor, course)
    if budget > Decimal(str(rules['maximum_task_budget'])):
        raise AdapterError('POLICY_BUDGET_EXCEEDED')


# 将已经冻结并验哈希的推荐输入登记为唯一正式 B 任务。
async def _insert_recommendation_job(db, actor, course, profile, refs, budget, prefix):
    refs['budget_limit'] = format(budget.normalize(), 'f')
    job = str(uuid4())
    await b.execute(db, """INSERT INTO ea.task_run(id,org_id,course_id,requested_by,operation,idempotency_key,
        input_hash,input_refs,max_attempts,budget_limit) VALUES(:id,:org,:course,:actor,'recommend',:key,
        :hash,CAST(:refs AS jsonb),1,:budget)""", id=job, org=actor.org_id, course=course,
        actor=actor.principal_id, key=prefix+str(profile['id']), hash=b.digest(refs),
        refs=b.canonical(refs), budget=budget)
    return job


# 兼容原有成绩证据事件，将规则统计画像冻结为正式 B 输入。
async def register_grade(db, event, budget, input_store, *, allow_demo=False):
    org, course, student = event['org_id'], event['course_id'], event['payload']['student_id']
    actor = await _student_actor(db, org, student)
    profile = await ri.current_profile(db, actor, course, student)
    if not profile or str(profile['id']) != str(event['aggregate_id']):
        raise AdapterError('STALE_PROFILE')
    if profile['provenance'] not in ({'real', 'demo'} if allow_demo else {'real'}):
        raise AdapterError('GRADE_PROVENANCE_NOT_AUTHORIZED')
    records, live = await ri.evidence_scope(db, profile)
    ids = {eid for group in records.values() for eid in group}
    if not ids or ids != set(live):
        raise AdapterError('STALE_EVIDENCE')

    await _check_budget(db, actor, course, budget)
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
    if profile['provenance'] == 'demo':
        refs['demo_grade_authorized'] = True
    return await _insert_recommendation_job(db, actor, course, profile, refs, budget, 'auto-grade:')


# 消费完整研究画像事件，只有最新、可用且证据仍有效的版本才能登记正式 B。
async def register_profile(db, event, budget, input_store, *, allow_demo=False):
    payload = event.get('payload') or {}
    org, course, student = event['org_id'], event['course_id'], payload.get('student_id')
    if student is None or payload.get('method_kind') != 'research_prototype':
        raise AdapterError('RESEARCH_PROFILE_REQUIRED')
    actor = await _student_actor(db, org, student)
    profile = await ri.current_profile(db, actor, course, student)
    if (not profile or str(profile['id']) != str(event['aggregate_id'])
            or str(profile['id']) != str(payload.get('profile_version_id'))
            or profile['version'] != payload.get('version')):
        raise AdapterError('STALE_PROFILE')
    if profile['method_kind'] != 'research_prototype' or profile['capability_status'] not in {'connected', 'unvalidated'}:
        raise AdapterError('RESEARCH_PROFILE_REQUIRED')
    if profile['provenance'] not in ({'real', 'demo'} if allow_demo else {'real'}):
        raise AdapterError('PROFILE_PROVENANCE_NOT_AUTHORIZED')
    source = profile.get('research_fields', {}).get('recommendation_input', {})
    if (source.get('profile_sha256') != payload.get('profile_sha256')
            or source.get('catalog_sha256') != payload.get('catalog_sha256')):
        raise AdapterError('FROZEN_INPUT_MISMATCH')
    records, live = await ri.evidence_scope(db, profile)
    if any(not ids.issubset(live) for ids in records.values()):
        raise AdapterError('STALE_EVIDENCE')
    await _check_budget(db, actor, course, budget)
    points = await b.rows(db, """SELECT DISTINCT ON (code) code FROM ea.knowledge_point
        WHERE org_id=:org AND course_id=:course ORDER BY code,version DESC""", org=org, course=course)
    from recommendation_input import freeze_registration
    refs = freeze_registration(input_store, profile, [point['code'] for point in points])
    if profile['provenance'] == 'demo':
        refs['demo_grade_authorized'] = True
    return await _insert_recommendation_job(db, actor, course, profile, refs, budget, 'auto-profile:')


# 复用同一事务领取既有任务或消费一个待发布事件。
async def _next_job(sessions, budget, input_store, event_type, key_prefix, register, *, allow_demo=False):
    async with sessions() as db:
        queued = await b.one(db, """SELECT id FROM ea.task_run WHERE operation='recommend' AND status='queued'
            AND idempotency_key LIKE :prefix AND not_before<=now() AND budget_limit<=:budget
            AND (input_refs->>'provenance'='real' OR :allow_demo)
            ORDER BY created_at,id LIMIT 1""", prefix=key_prefix+'%', budget=budget, allow_demo=allow_demo)
        if queued:
            return queued['id']
        event = await b.one(db, """SELECT * FROM ea.outbox_event WHERE event_type=:event
            AND published_at IS NULL AND dead_letter_at IS NULL AND available_at<=now()
            AND (payload->>'provenance'='real' OR (:allow_demo AND payload->>'provenance'='demo'))
            ORDER BY created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED""",
            event=event_type, allow_demo=allow_demo)
        if not event:
            return None
        try:
            job = await register(db, event, budget, input_store, allow_demo=allow_demo)
        except HTTPException as exc:
            if exc.status_code >= 500:
                raise
            job = None
        except AdapterError as exc:
            if exc.code in {'INPUT_ARTIFACT_UNAVAILABLE', 'ADAPTER_STORE_UNAVAILABLE'}:
                raise
            job = None
        if job is None:
            await b.execute(db, """UPDATE ea.outbox_event SET dead_letter_at=now(),
                delivery_attempts=delivery_attempts+1 WHERE id=:id""", id=event['id'])
        else:
            await b.execute(db, """UPDATE ea.outbox_event SET published_at=now(),
                delivery_attempts=delivery_attempts+1 WHERE id=:id""", id=event['id'])
        await db.commit()
        return job


# 领取成绩完成事件并登记正式 B，保留原有调用入口。
async def next_grade_job(sessions, budget, input_store, *, allow_demo=False):
    return await _next_job(sessions, budget, input_store, 'recommendation.grade_ready',
                           'auto-grade:', register_grade, allow_demo=allow_demo)


# 领取画像完成事件并登记正式 B，保留原有调用入口。
async def next_profile_job(sessions, budget, input_store, *, allow_demo=False):
    return await _next_job(sessions, budget, input_store, PROFILE_READY_EVENT,
                           'auto-profile:', register_profile, allow_demo=allow_demo)
