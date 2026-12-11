"""Persist trusted B decisions and resolve their frozen exercise set under live scopes."""
import os
from decimal import Decimal, InvalidOperation
import sqlite3
from uuid import uuid4

from src.education import business as b
from src.education.recommendation_mapping import resolve_exercises
from src.education.security import fail, require_course

EVENT = 'recommendation.imported.B.v1'


async def current_profile(db, actor, course, student):
    if actor.role != 'student' or actor.user_id != student:
        fail('SCOPE_DENIED', 403)
    await require_course(db, actor, course, student_id=student)
    await b.execute(db, 'SELECT pg_advisory_xact_lock(hashtextextended(:key,0))',
                    key=f'profile:{actor.org_id}:{course}:{student}')
    return await b.one(db, """SELECT * FROM ea.profile_version
        WHERE org_id=:org AND course_id=:course AND student_id=:student
        ORDER BY version DESC LIMIT 1""", org=actor.org_id, course=course, student=student)


async def evidence_scope(db, profile):
    """Recheck every input evidence, including evidence omitted from the model's citations."""
    manifest = profile['evidence_manifest']
    ids = {entry['evidence_id'] for entry in manifest}
    records = {}
    for entry in manifest:
        record = entry.get('record_id', entry['evidence_id'])
        records.setdefault(record, set()).add(entry['evidence_id'])
    if not ids:
        return records, {}
    # The membership check already locked the student's active scope. Lock note
    # consents before inspecting them so a committed revocation cannot be imported.
    await b.execute(db, """SELECT p.id FROM ea.note_permission p JOIN ea.evidence_event e
        ON e.note_permission_id=p.id WHERE e.id=ANY(CAST(:ids AS uuid[]))
        ORDER BY p.id FOR SHARE OF p""", ids=list(ids))
    rows = await b.rows(db, """SELECT e.id,e.knowledge_point_id FROM ea.evidence_event e
        WHERE e.org_id=:org AND e.course_id=:course AND e.student_id=:student
          AND e.id=ANY(CAST(:ids AS uuid[]))
          AND NOT EXISTS (SELECT 1 FROM ea.grade_revision n WHERE n.supersedes_id=e.grade_revision_id)
          AND (e.note_permission_id IS NULL OR EXISTS (SELECT 1 FROM ea.note_permission p
            WHERE p.id=e.note_permission_id AND p.purpose='profile_use' AND p.revoked_at IS NULL
              AND p.starts_at<=now() AND (p.expires_at IS NULL OR p.expires_at>now())))""",
        org=profile['org_id'], course=profile['course_id'], student=profile['student_id'], ids=list(ids))
    return records, {str(e['id']): str(e['knowledge_point_id']) for e in rows}


# 核对本人课程权限与有效证据，原子登记冻结输入、预算和幂等回执。
async def register(db, actor, course, student, expected, request):
    store = os.environ.get('EA_RECOMMENDATION_INPUT_STORE')
    if not store:
        if actor.role != 'student' or actor.user_id != student:
            fail('SCOPE_DENIED', 403)
        await require_course(db, actor, course, student_id=student)
        fail('RECOMMENDATION_EXECUTION_UNAVAILABLE', 503)
    profile = await current_profile(db, actor, course, student)
    if not profile or str(profile['id']) != str(expected):
        fail('STALE_PROFILE', 409)
    if profile['method_kind'] != 'research_prototype' or profile['capability_status'] not in {'connected', 'unvalidated'}:
        fail('RESEARCH_PROFILE_REQUIRED', 409)
    if not isinstance(profile.get('research_fields', {}).get('recommendation_input'), dict):
        fail('PROFILE_ARTIFACT_REQUIRED', 409)
    records, live = await evidence_scope(db, profile)
    if any(not ids.issubset(live) for ids in records.values()):
        fail('STALE_EVIDENCE', 409)
    points = await b.rows(db, 'SELECT DISTINCT code FROM ea.knowledge_point WHERE org_id=:org AND course_id=:course',
                          org=actor.org_id, course=course)
    from recommendation_input import freeze_registration
    from research_adapter import AdapterError
    try:
        refs = freeze_registration(store, profile, [p['code'] for p in points])
    except AdapterError as exc:
        fail(exc.code, 409)
    try:
        budget = Decimal(os.environ.get('EA_RECOMMENDATION_TASK_BUDGET', '0'))
        if not budget.is_finite() or not 0 <= budget < 100000000 or budget != budget.quantize(Decimal('0.000001')):
            raise ValueError
    except (InvalidOperation, ValueError):
        fail('INVALID_SERVER_BUDGET', 503)
    if budget:
        rules = await b.current_policy(db, actor, course)
        if budget > Decimal(str(rules['maximum_task_budget'])):
            fail('POLICY_BUDGET_EXCEEDED', 422)
        refs['budget_limit'] = format(budget.normalize(), 'f')

    # 由 write_once 统一提交任务行及审计记录。
    async def insert():
        job = str(uuid4())
        await b.execute(db, """INSERT INTO ea.task_run(id,org_id,course_id,requested_by,operation,
            idempotency_key,input_hash,input_refs,max_attempts,budget_limit)
            VALUES(:id,:org,:course,:actor,'recommend',:key,:hash,CAST(:refs AS jsonb),1,:budget)""",
            id=job, org=actor.org_id, course=course, actor=actor.principal_id, key=request.headers['idempotency-key'],
            hash=b.digest(refs), refs=b.canonical(refs), budget=budget)
        return {'task_id':job, 'profile_version_id':str(expected), 'version':profile['version']}
    return await b.write_once(db, actor, request, 'recommendation.register', refs, course, insert)


async def live_matches(db, actor, course, concepts, profile_id, *, lock):
    if not concepts:
        return []
    result = await resolve_exercises(db, actor, course, concepts, profile_version_id=profile_id)
    matches = result['items']
    if matches and lock:
        # Publication, assignment and attempt writers lock these same rows.
        # Repeat the visibility query after waiting and only freeze locked bindings.
        candidates = [item['binding_id'] for item in matches]
        locked = await b.rows(db, """SELECT ab.id FROM ea.assignment_binding ab
            JOIN ea.resource_version v ON v.id=ab.resource_version_id
            JOIN ea.resource r ON r.id=v.resource_id
            JOIN ea.assignment_recipient rec ON rec.binding_id=ab.id AND rec.student_id=:student
            JOIN public.usergroupuser m ON m.usergroup_id=ab.usergroup_id AND m.user_id=:student
                AND m.org_id=ab.org_id
            JOIN public.usergroupresource g ON g.usergroup_id=m.usergroup_id AND g.org_id=m.org_id
            JOIN public.course c ON c.id=ab.course_id AND c.org_id=g.org_id AND c.course_uuid=g.resource_uuid
            WHERE ab.id=ANY(CAST(:ids AS uuid[])) ORDER BY ab.id
            FOR SHARE OF rec,ab,r,m,g""", ids=candidates, student=actor.user_id)
        locked_ids = {str(row['id']) for row in locked}
        checked = await resolve_exercises(db, actor, course, concepts, profile_version_id=profile_id)
        matches = [item for item in checked['items'] if item['binding_id'] in locked_ids]
    return matches


# 在单一事务内校验并保存版本、条目、事件和回执；命令调用时由外层提交。
async def import_result(db, actor, course, student, task_id, *, worker=False, storage=None, commit=True):
    profile = await current_profile(db, actor, course, student)
    task = b.must(await b.one(db, """SELECT * FROM ea.task_run WHERE id=:id AND org_id=:org
        AND course_id=:course AND requested_by=:actor AND operation='recommend' FOR UPDATE""",
        id=task_id, org=actor.org_id, course=course, actor=actor.principal_id))
    refs = task['input_refs']
    if 'context_sha256' in refs and b.digest(refs) != task['input_hash']:
        fail('FROZEN_INPUT_MISMATCH', 409)
    if refs.get('student_id') != student:
        fail('SCOPE_DENIED', 403)
    if not profile or str(profile['id']) != refs['profile_version_id']:
        fail('STALE_PROFILE', 409)
    if task['status'] == 'cancelled' or task['execution_epoch'] != 0:
        fail('TASK_CANCELLED', 409)
    records, live = await evidence_scope(db, profile)
    if len(live) != len({e['evidence_id'] for e in profile['evidence_manifest']}):
        fail('STALE_EVIDENCE', 409)
    if task['status'] == 'succeeded':
        return task['result_refs']  # Receipt only. Never replay previous access links.
    if refs.get('budget_limit'):
        if not worker:
            fail('WORKER_IMPORT_REQUIRED', 409)
        if task['status'] != 'running':
            fail('TASK_TERMINAL', 409)
    if task['status'] not in {'queued', 'running'}:
        fail('TASK_TERMINAL', 409)
    storage = storage or os.environ.get('EA_RECOMMENDATION_STORE')
    if not storage:
        fail('ADAPTER_STORE_UNCONFIGURED', 503)
    from recommendation_artifact import read_result
    from research_adapter import AdapterError
    try:
        decision = read_result(storage, task, profile, actor.principal_id)
    except AdapterError as exc:
        fail(exc.code, 503 if exc.code == 'ADAPTER_STORE_UNAVAILABLE' else 409)
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
        fail('INVALID_RESEARCH_ARTIFACT', 409)
    citations = {}
    for rid in decision['research_evidence_ids']:
        if rid not in records:
            fail('UNMAPPED_EVIDENCE', 409)
        citations[rid] = sorted(records[rid])
    matches = await live_matches(db, actor, course, decision['concept_ids'], refs['profile_version_id'], lock=True)
    pins = [{k: item[k] for k in ('binding_id','binding_version','recipient_id',
            'resource_version_id','publication_event_id','knowledge_point_ids')} for item in matches]
    version = str(uuid4())
    receipt = {'recommendation_version_id': version, 'task_id': str(task_id)}
    snapshot = {**refs, **decision, **receipt, 'org_id': actor.org_id, 'course_id': course,
                'strategy': 'research_B', 'evidence_refs': citations, 'resources': pins}
    await b.execute(db, """INSERT INTO ea.recommendation_version
        (id,org_id,course_id,student_id,profile_version_id,method_version,task_id,provenance,state,reason)
        VALUES(:id,:org,:course,:student,:profile,:method,:task,:source,:state,:reason)""",
        id=version, org=actor.org_id, course=course, student=student, profile=profile['id'],
        method='research-B-v1:'+str(task_id), task=task_id, source=decision['provenance'],
        state='ready' if pins else 'no_content', reason=decision['reason'])
    # The existing item table requires one actual knowledge/evidence pair. Keep all pairs
    # and even evidence-free decisions in the immutable handoff without inventing UUIDs.
    rank = 0
    cited = sorted({eid for values in citations.values() for eid in values})
    for pin in pins:
        targets = set(pin['knowledge_point_ids'].values())
        for eid in cited:
            if live[eid] in targets:
                rank += 1
                await b.execute(db, """INSERT INTO ea.recommendation_item
                    (org_id,course_id,student_id,recommendation_version_id,rank,knowledge_point_id,
                     evidence_id,binding_id,recipient_id,reason)
                    VALUES(:org,:course,:student,:version,:rank,:kp,:evidence,:binding,:recipient,:reason)""",
                    org=actor.org_id, course=course, student=student, version=version, rank=rank,
                    kp=live[eid], evidence=eid, binding=pin['binding_id'], recipient=pin['recipient_id'],
                    reason=decision['reason'])
    await b.execute(db, """INSERT INTO ea.outbox_event(org_id,course_id,event_type,aggregate_type,
        aggregate_id,deduplication_key,payload) VALUES(:org,:course,:event,'recommendation_version',
        :version,:key,CAST(:snapshot AS jsonb))""", org=actor.org_id, course=course, event=EVENT,
        version=version, key=str(task_id), snapshot=b.canonical(snapshot))
    await b.execute(db, """UPDATE ea.task_run SET status='succeeded',error_code=NULL,completed_at=now(),updated_at=now(),
        lease_until=NULL,result_refs=CAST(:receipt AS jsonb) WHERE id=:id""",
        receipt=b.canonical(receipt), id=task_id)
    if commit:
        await db.commit()
    return receipt


# 读取指定研究推荐或最近一条历史推荐，不用当前画像过滤掉待解释的旧版本。
async def _decision_row(db, actor, course, student, version):
    base = """SELECT r.id,r.profile_version_id,r.method_version AS import_method_version,
        r.created_at AS recommendation_created_at,e.payload,t.id AS task_id
        FROM ea.recommendation_version r JOIN ea.task_run t ON t.id=r.task_id
        JOIN ea.outbox_event e ON e.aggregate_id=r.id AND e.org_id=r.org_id AND e.event_type=:event
        WHERE r.org_id=:org AND r.course_id=:course AND r.student_id=:student"""
    if version is not None:
        return await b.one(db, base + " AND r.id=:version ORDER BY t.created_at DESC,t.id DESC LIMIT 1",
                           event=EVENT, org=actor.org_id, course=course, student=student, version=version)
    return await b.one(db, base + " ORDER BY t.created_at DESC,t.id DESC LIMIT 1",
                       event=EVENT, org=actor.org_id, course=course, student=student)


async def teacher_bank_gap(db, actor, course, student, profile_id):
    """Return only the knowledge targets that had no matching exercise at selection time."""
    if actor.role != 'teacher' or not profile_id:
        return None
    await require_course(db, actor, course, action='profile.read', student_id=student)
    decision = await _decision_row(db, actor, course, student, None)
    if not decision or str(decision['profile_version_id']) != str(profile_id):
        return None
    selection = decision['payload']
    if selection['decision'] == 'insufficient_evidence' or selection['resources'] or not selection['concept_ids']:
        return None
    profile = await b.one(db, """SELECT * FROM ea.profile_version
        WHERE org_id=:org AND course_id=:course AND student_id=:student
        ORDER BY version DESC LIMIT 1""", org=actor.org_id, course=course, student=student)
    if not profile or str(profile['id']) != str(profile_id):
        return None
    _, live = await evidence_scope(db, profile)
    if set(live) != {str(entry['evidence_id']) for entry in profile['evidence_manifest']}:
        return None
    return {'concept_ids': selection['concept_ids']}


# 将不可变交接中的证据映射转换为稳定、可排序且不包含正文的响应结构。
def _evidence_citations(snapshot):
    citations = []
    for record_id, evidence_ids in sorted(snapshot.get('evidence_refs', {}).items()):
        citations.append({
            'record_id': str(record_id),
            'evidence_ids': sorted(str(evidence_id) for evidence_id in evidence_ids),
        })
    return citations


# 汇总理由、证据与画像/推荐版本，保留旧顶层字段供现有前端兼容。
def _decision_view(decision, snapshot):
    recommendation_id = str(decision['id'])
    research_reason = snapshot.get('research_reason') or snapshot['reason']
    citations = _evidence_citations(snapshot)
    version_context = {
        'recommendation_version_id': recommendation_id,
        'profile_version_id': str(snapshot['profile_version_id']),
        'profile_version': snapshot.get('version'),
        'task_id': str(decision['task_id']),
        'method_version': snapshot.get('prompt_version'),
        'import_method_version': decision.get('import_method_version'),
        'context_sha256': snapshot.get('context_sha256'),
        'artifact_sha256': snapshot.get('artifact_sha256'),
    }
    return {
        **{key: snapshot[key] for key in ('course_id','student_id','profile_version_id','strategy','provenance')},
        'id': recommendation_id,
        'recommendation_version_id': recommendation_id,
        'profile_version': snapshot.get('version'),
        'task_id': str(decision['task_id']),
        'created_at': decision.get('recommendation_created_at'),
        'items': [],
        'etag': b.etag(decision['id']),
        'reason': snapshot['reason'],
        'research_reason': research_reason,
        'reasoning': {
            'display_reason': snapshot['reason'],
            'research_reason': research_reason,
            'uncertainties': snapshot['uncertainties'],
        },
        'concept_ids': snapshot['concept_ids'],
        'evidence_refs': snapshot['evidence_refs'],
        'evidence_citations': citations,
        'evidence_count': sum(len(item['evidence_ids']) for item in citations),
        'uncertainties': snapshot['uncertainties'],
        'method_version': snapshot['prompt_version'],
        'research_decision_id': snapshot['research_decision_id'],
        'version_context': version_context,
    }


# 构造统一旧推荐失效投影，保留版本审计信息但清空所有可执行入口。
def _stale_view(view, code, reason, **details):
    invalidation = {'code': code, **details}
    stale = {**view, 'state': 'stale', 'reason': reason, 'items': [], 'invalidation': invalidation}
    stale.pop('evidence_refs', None)
    stale['evidence_citations'] = []
    stale['reasoning'] = {**view['reasoning'], 'display_reason': reason, 'status': 'stale'}
    return stale


# 读取正式 B 推荐并实时区分画像、证据和练习资源三类失效原因。
async def read_decision(db, actor, course, student, version=None):
    profile = await current_profile(db, actor, course, student)
    decision = await _decision_row(db, actor, course, student, version)
    if not decision:
        if version is not None:
            fail('STALE_RECOMMENDATION', 409)
        return None
    snap = decision['payload']
    view = _decision_view(decision, snap)
    if not profile:
        return _stale_view(
            view,
            'profile_unavailable',
            '生成本推荐的画像当前不可用，请等待画像和推荐更新。',
        )
    if str(decision['profile_version_id']) != str(profile['id']):
        return _stale_view(
            view,
            'profile_superseded',
            '学习画像已有新版本，这条旧推荐已停止使用，请读取最新建议。',
            current_profile_version_id=str(profile['id']),
        )
    _, live = await evidence_scope(db, profile)
    expected_evidence = {str(e['evidence_id']) for e in profile['evidence_manifest']}
    if set(live) != expected_evidence:
        return _stale_view(
            view,
            'evidence_changed',
            '生成本推荐所依据的成绩、授权或学习证据已变化，请等待重新推荐。',
        )
    if snap['decision'] == 'insufficient_evidence':
        return {**view, 'state': 'insufficient_evidence'}
    resources = snap['resources']
    if resources:
        visible = await live_matches(db, actor, course, snap['concept_ids'], snap['profile_version_id'],
                                     lock=version is not None)
        pins = {p['binding_id']: p for p in resources}
        for item in visible:
            pin = pins.get(item['binding_id'])
            if pin and all(item[key] == value for key,value in pin.items()):
                item['open_api_path'] = (f"/courses/{course}/students/{student}/recommendations/"
                                         f"{view['id']}/exercises/{item['binding_id']}")
                view['items'].append(item)
        unavailable = max(0, len(pins) - len(view['items']))
        if not view['items']:
            return _stale_view(
                view,
                'resources_unavailable',
                '这条推荐原有的练习已撤回、过期或当前无权访问，请读取最新建议。',
                unavailable_count=len(pins),
                total_count=len(pins),
            )
        view['availability'] = {
            'status': 'partial' if unavailable else 'current',
            'unavailable_count': unavailable,
            'total_count': len(pins),
        }
    return {**view, 'state': 'ready' if view['items'] else 'no_content'}
