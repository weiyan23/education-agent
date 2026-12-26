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
    if not profile or profile_blocked(profile) or str(profile['id']) != str(expected):
        fail('STALE_PROFILE', 409)
    if profile['method_kind'] != 'research_prototype' or profile['capability_status'] not in {'connected', 'unvalidated'}:
        fail('RESEARCH_PROFILE_REQUIRED', 409)
    if not isinstance(profile.get('research_fields', {}).get('recommendation_input'), dict):
        fail('PROFILE_ARTIFACT_REQUIRED', 409)
    records, live = await evidence_scope(db, profile)
    if any(not ids.issubset(live) for ids in records.values()):
        fail('STALE_EVIDENCE', 409)
    catalog = await b.course_knowledge_points(db, actor.org_id, course)
    from recommendation_input import freeze_registration
    from research_adapter import AdapterError
    try:
        refs = freeze_registration(store, profile, list(catalog.canonical_code_to_id))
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


async def live_matches(db, actor, course, concepts, profile_id, *, lock, point_id=None):
    if not concepts:
        return []
    options = {'profile_version_id': profile_id}
    if point_id is not None:
        options['point_id'] = point_id
    result = await resolve_exercises(db, actor, course, concepts, **options)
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
        checked = await resolve_exercises(db, actor, course, concepts, **options)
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
    if not profile or profile_blocked(profile) or str(profile['id']) != refs['profile_version_id']:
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
    # 保存原始需求与选题结果，作答资格仍在访问时复核。
    receipt = await _save_selection(db, actor, course, student, profile, task_id, refs,
                                    decision, citations, live)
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
        return await b.one(db, base + " AND r.id=:version ORDER BY t.created_at DESC,t.id DESC,r.created_at DESC LIMIT 1",
                           event=EVENT, org=actor.org_id, course=course, student=student, version=version)
    return await b.one(db, base + " ORDER BY t.created_at DESC,t.id DESC,r.created_at DESC LIMIT 1",
                       event=EVENT, org=actor.org_id, course=course, student=student)


def _gap_outcomes(sequence):
    # A strong learner waiting for a cross-concept task has a genuine bank gap.
    # A diagnosis without evidence must not create a new teaching assignment.
    return [outcome for outcome in sequence.get('outcomes', [])
            if outcome['state'] == 'no_content'
            or (outcome['state'] == 'deferred' and outcome['strategy'] == 'extension')]


async def teacher_bank_gap(db, actor, course, student, profile_id):
    """仅向教师返回缺题目标，不传递学生原始证据。"""
    if actor.role != 'teacher' or not profile_id:
        return None
    await require_course(db, actor, course, action='profile.read', student_id=student)
    decision = await _decision_row(db, actor, course, student, None)
    if not decision:
        return None
    profile = await b.one(db, """SELECT * FROM ea.profile_version
        WHERE org_id=:org AND course_id=:course AND student_id=:student
        ORDER BY version DESC LIMIT 1""", org=actor.org_id, course=course, student=student)
    if not profile or profile_blocked(profile) or str(profile['id']) != str(profile_id):
        return None
    selection = decision['payload']
    changed = (str(decision['profile_version_id']) != str(profile_id)
               and not await same_grade_inputs(db, profile, decision['profile_version_id']))
    if changed:
        # 重批改变了诊断，按学生当前可见题库重算缺口，不能复用旧推荐编号。
        if (profile.get('method_kind') != 'research_prototype'
                or profile.get('trigger_type') not in ('grade_effective', 'grade_corrected')
                or not (profile.get('research_fields') or {}).get('profile_dimensions')):
            return None
        from src.education.recommendation_grades import _student_actor
        from research_adapter import AdapterError
        try:
            learner = await _student_actor(db, actor.org_id, student)
        except AdapterError:
            return None
        points = await observed_practice_points(db, profile)
        selection = await _profile_selection(db, learner, profile, points) if points else None
        if not selection:
            return None
    else:
        _, live = await evidence_scope(db, profile)
        if set(live) != {str(entry['evidence_id']) for entry in profile['evidence_manifest']}:
            return None
    if 'practice_sequence' in selection:
        gaps = _gap_outcomes(selection['practice_sequence'])
        missing = [o['concept_id'] for o in gaps]
    else:
        missing = [] if selection['resources'] else selection['concept_ids']
    if selection['decision'] == 'insufficient_evidence' or not missing:
        return None
    gap = {'concept_ids': missing}
    if 'practice_sequence' in selection:
        points = {n['concept_id']: n.get('knowledge_point_id')
                  for n in (selection.get('practice_plan') or {}).get('needs', [])}
        gap['details'] = [_gap_detail(o) for o in gaps]
        for detail in gap['details']:
            if point_id := points.get(detail['concept_id']):
                detail['knowledge_point_id'] = point_id
        if not changed and selection.get('practice_plan'):
            gap['recommendation_id'] = str(decision['id'])
    return gap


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


def student_recommendation(view):
    """Keep the navigation and learning guidance; citations remain in the audit record."""
    keys = ('id','recommendation_version_id','profile_version','profile_version_id','course_id','student_id',
            'strategy','state','provenance','method_version','reason','items','etag','concept_ids',
            'task_id','created_at','invalidation','availability')
    result = {key: view[key] for key in keys if key in view}
    if view['state'] == 'deferred':
        result['reason'] = ('基础已稳定掌握，暂不需补救推荐。当前暂无合适的进阶综合练习。'
                            if view.get('stable_basic') else '已有多次正向表现，暂时没有适合的进阶综合练习。')
    elif view['state'] == 'insufficient_evidence':
        result['reason'] = '当前学习记录还不足以选择针对性练习。'
    elif view['state'] != 'stale' and view.get('research_reason') == view['reason']:
        # Older imports may store the raw model response as their only reason.
        result['reason'] = '已根据本课程的学习记录选择后续练习目标。'
    return result


# 构造统一旧推荐失效投影，保留版本审计信息但清空所有可执行入口。
def _stale_view(view, code, reason, **details):
    invalidation = {'code': code, **details}
    stale = {**view, 'state': 'stale', 'reason': reason, 'items': [], 'invalidation': invalidation}
    stale.pop('evidence_refs', None)
    stale['evidence_citations'] = []
    stale['reasoning'] = {**view.get('reasoning', {}), 'display_reason': reason, 'status': 'stale'}
    return stale


def profile_blocked(profile):
    fields = profile.get('research_fields') or {}
    nodes = (profile, fields, fields.get('profile_dimensions'), fields.get('profile_snapshot_meta'))
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if node.get('update_status') in ('stale', 'invalidated', 'running'):
            return True
        if node.get('is_eligible_for_recommendation') is False:
            return True
    return False


async def observed_practice_points(db, profile):
    """Only the last submitted answer per point can trigger a new practice suggestion."""
    fields = profile.get('research_fields') or {}
    rows = fields.get('exposed_issues') or []
    issues = {item['evidence_id']: item for item in (rows if isinstance(rows,list) else rows.get('items', []))
              if item.get('status') == 'Bad'}
    if not issues:
        return []
    records, live = await evidence_scope(db, profile)
    if any(not ids.issubset(live) for ids in records.values()):
        return []
    latest = await b.rows(db, """
        SELECT k.code,k.label,e.id AS evidence_id,e.knowledge_point_id
          FROM ea.evidence_event e JOIN ea.knowledge_point k ON k.id=e.knowledge_point_id
          JOIN ea.grade_revision g ON g.id=e.grade_revision_id
          JOIN ea.submission s ON s.id=g.submission_id
         WHERE e.org_id=:org AND e.course_id=:course AND e.student_id=:student
           AND e.source_type='effective_grade' AND e.note_permission_id IS NULL
           AND NOT EXISTS (SELECT 1 FROM ea.grade_revision n WHERE n.supersedes_id=g.id)
         ORDER BY s.accepted_at DESC,s.id DESC,e.id""",
        org=profile['org_id'], course=profile['course_id'], student=profile['student_id'])
    catalog = await b.course_knowledge_points(db, profile['org_id'], profile['course_id'])
    result = []
    seen = set()
    for row in latest:
        point = catalog.resolve_id(row['knowledge_point_id'])
        if not point or point in seen:
            continue
        seen.add(point)
        key = str(row['evidence_id'])
        issue = issues.get(key)
        code = catalog.canonical_id_to_code[point]
        if (key in live and issue and issue['concept_code'] == code
                and point == issue['knowledge_point_id']):
            result.append(dict(row, code=code, knowledge_point_id=point, label=catalog.canonical_labels[code]))
    return result


async def teacher_trace(db, actor, profile, visible_ids):
    """Trace the current recommendation only, never attach a previous decision to a new grade."""
    decision = await _decision_row(db, actor, profile['course_id'], profile['student_id'], None)
    if decision and str(decision['profile_version_id']) == str(profile['id']):
        snap = decision['payload']
        ids = sorted({str(e) for group in snap.get('evidence_refs', {}).values() for e in group})
        if not ids or not set(ids).issubset(visible_ids):
            return None
        return dict(profile_version=profile['version'], evidence_ids=ids, targets=snap['concept_ids'],
                    reason=snap.get('research_reason') or snap['reason'],
                    mode='fixture' if snap['provenance'] == 'simulated' else 'model')
    points = await observed_practice_points(db, profile)
    ids = [str(row['evidence_id']) for row in points]
    if ids and set(ids).issubset(visible_ids):
        return dict(profile_version=profile['version'], evidence_ids=ids, mode='course_rule',
                    targets=[row['label'] for row in points],
                    reason='最近一次作答出现可复核的问题，优先匹配同知识点、仍可作答的练习。')
    return None


async def same_grade_inputs(db, profile, original_id, *, replacements=None):
    """Keep an earlier choice only when all grading inputs and diagnoses are still equivalent."""
    if profile.get('trigger_type') not in ('grade_corrected', 'rebuild'):
        return False
    if profile['trigger_type'] == 'rebuild' and not str(profile.get('trigger_event_key')).startswith('self_report:'):
        return False
    if profile.get('method_kind') not in ('rule_statistics', 'research_prototype'):
        return False
    original = await b.one(db, """SELECT evidence_manifest,research_fields FROM ea.profile_version
        WHERE id=:id AND org_id=:org AND course_id=:course AND student_id=:student
          AND method_kind=:kind AND method_version=:method AND provenance=:source""",
        id=original_id, org=profile['org_id'], course=profile['course_id'], student=profile['student_id'],
        kind=profile['method_kind'], method=profile['method_version'], source=profile['provenance'])
    if not original:
        return False
    if profile['method_kind'] == 'research_prototype':
        def diagnostics(row):
            fields = row.get('research_fields') or {}
            issues = fields.get('exposed_issues') or []
            issues = issues if isinstance(issues, list) else issues.get('items', [])
            dimensions = fields.get('profile_dimensions') or {}
            mastery = dimensions.get('items', dimensions).get('knowledge_mastery', {}).get('concepts', {})
            return (sorted(tuple(str(x.get(k) or '') for k in
                    ('submission_id','concept_code','item_id','status','error_category','error_subtype','error_type'))
                    for x in issues), {k:v.get('mastery_tier') for k,v in mastery.items()})
        if diagnostics(original) != diagnostics(profile):
            return False
    before, after = ({str(e['evidence_id']) for e in p['evidence_manifest']} for p in (original, profile))
    if not before or not after:
        return False
    # Voluntary self-reports do not diagnose subject mastery. Ignore only verified
    # self-reports, never drop a revoked note or an unrecognised evidence source.
    if profile['method_kind'] == 'research_prototype':
        reports = await b.rows(db, """SELECT id FROM ea.evidence_event
            WHERE org_id=:org AND course_id=:course AND student_id=:student
              AND source_type='observation' AND judgment_source='self_report'
              AND note_permission_id IS NULL AND id=ANY(CAST(:ids AS uuid[]))""",
            org=profile['org_id'], course=profile['course_id'], student=profile['student_id'], ids=sorted(before | after))
        sr_ids = {str(row['id']) for row in reports}
        before, after = before - sr_ids, after - sr_ids
    if not before or len(before) != len(after):
        return False
    rows = await b.rows(db, """SELECT e.id,g.submission_id,e.knowledge_point_id,e.provenance,e.judgment_source,e.summary
        FROM ea.evidence_event e JOIN ea.grade_revision g ON g.id=e.grade_revision_id
        WHERE e.org_id=:org AND e.course_id=:course AND e.student_id=:student
          AND e.source_type='effective_grade' AND e.note_permission_id IS NULL AND e.id=ANY(CAST(:ids AS uuid[]))""",
        org=profile['org_id'], course=profile['course_id'], student=profile['student_id'], ids=sorted(before | after))
    if len(rows) != len(before | after):
        return False
    def grade_inputs(ids):
        return {(r['submission_id'], r['knowledge_point_id']): (r['provenance'], r['judgment_source'], r['summary'])
                for r in rows if str(r['id']) in ids}

    old_inputs, new_inputs = grade_inputs(before), grade_inputs(after)
    if len(old_inputs) != len(before) or old_inputs != new_inputs:
        return False
    if replacements is not None:
        by_source = {(r['submission_id'], r['knowledge_point_id']): str(r['id'])
                     for r in rows if str(r['id']) in after}
        replacements.update({str(r['id']): by_source[r['submission_id'], r['knowledge_point_id']]
                             for r in rows if str(r['id']) in before})
    return True


async def _profile_selection(db, actor, profile, points):
    """A local rule can bridge regrading without silently spending a second model budget."""
    from recommendation.profile_handoff import apply_profile
    from src.education.recommendation_candidates import resolve_practice_sequence

    course, student = profile['course_id'], profile['student_id']
    records, live = await evidence_scope(db, profile)
    if set(live) != {str(e['evidence_id']) for e in profile['evidence_manifest']}:
        return None
    codes = [p['code'] for p in points]
    plan = dict(schema='practice-needs-v1', student_id=str(student), profile_version_id=str(profile['id']),
                decision='recommend', needs=[dict(concept_id=code) for code in codes])
    apply_profile(plan, profile, set(records))
    if not all(need.get('v2') for need in plan['needs']):
        return None
    sequence = await resolve_practice_sequence(db, actor, course, plan)
    return dict(decision=plan['decision'], practice_plan=plan, practice_sequence=sequence)


async def _profile_practice(db, actor, profile, current, points, version):
    selection = await _profile_selection(db, actor, profile, points)
    if not selection:
        return None
    course, student = profile['course_id'], profile['student_id']
    plan, sequence = selection['practice_plan'], selection['practice_sequence']
    pins = sequence.pop('items')
    for pin in pins:
        pin['knowledge_point_ids'] = {pin['concept_id']: pin['knowledge_point_id']}
        pin['reason'] = _practice_reason(pin)
    snap = dict(resources=pins, practice_plan=plan, practice_sequence=sequence,
                student_id=student, course_id=course)
    view = dict(id=str(current['id']), course_id=course, student_id=student, items=[],
                profile_version_id=str(profile['id']), profile_version=profile['version'],
                method_version='profile-observation-practice-v1', strategy='course_rule',
                reason='根据最近一次有效作答，为你匹配了以下练习。' if pins else '当前题库暂无匹配的练习。',
                etag=b.etag(current['id']))
    return await _read_sequence(db, actor, profile, snap, view, lock=version is not None)


async def graded_item_practice(db, actor, profile, version=None):
    """Select available course exercises from the latest effective per-question marks."""
    if profile and profile_blocked(profile):
        return None
    if not profile or profile.get('method_kind') not in ('rule_statistics', 'research_prototype') or profile.get('trigger_type') not in {'grade_corrected', 'grade_effective'}:
        return None
    course, student = profile['course_id'], profile['student_id']
    current = await b.one(db, """SELECT id FROM ea.recommendation_version
        WHERE org_id=:org AND course_id=:course AND student_id=:student AND profile_version_id=:profile
          AND method_version='course-deadline-rule-v1' ORDER BY created_at DESC,id DESC LIMIT 1""",
        org=actor.org_id, course=course, student=student, profile=profile['id'])
    if not current or (version is not None and str(version) != str(current['id'])):
        return None
    research = profile['method_kind'] == 'research_prototype'
    if research:
        points = await observed_practice_points(db, profile)
        if points and (profile.get('research_fields') or {}).get('profile_dimensions'):
            return await _profile_practice(db, actor, profile, current, points, version)
    else:
        points = await b.rows(db, """
            WITH latest AS (
                SELECT DISTINCT ON (k.code) k.code,k.label,e.summary
                FROM ea.evidence_event e JOIN ea.knowledge_point k ON k.id=e.knowledge_point_id
                JOIN ea.grade_revision g ON g.id=e.grade_revision_id
                JOIN ea.submission s ON s.id=g.submission_id
                WHERE e.org_id=:org AND e.course_id=:course AND e.student_id=:student
                  AND e.source_type='effective_grade' AND e.note_permission_id IS NULL
                  AND NOT EXISTS (SELECT 1 FROM ea.grade_revision n WHERE n.supersedes_id=g.id)
                ORDER BY k.code,s.accepted_at DESC,s.id DESC
            )
            SELECT code,label FROM latest
            WHERE EXISTS (SELECT 1 FROM jsonb_array_elements(summary->'item_scores') item
                 WHERE (item->>'score')::numeric < (item->>'maximum_score')::numeric)
            ORDER BY code,label""", org=actor.org_id, course=course, student=student)
    matches = {}
    labels = []
    for point in points:
        items = await live_matches(db, actor, course, [point['code']], str(profile['id']), lock=version is not None)
        if items:
            labels.append(point['label'])
        for item in items:
            item['open_api_path'] = f"/courses/{course}/students/{student}/recommendations/{current['id']}/exercises/{item['binding_id']}"
            matches.setdefault(item['binding_id'], item)
    if not matches:
        return None
    return {'id':str(current['id']), 'course_id':course, 'student_id':student,
            'profile_version_id':str(profile['id']), 'profile_version':profile['version'],
            'method_version':'profile-observation-practice-v1' if research else 'graded-item-practice-v1', 'strategy':'course_rule', 'state':'ready',
            'reason':f"根据最近的作答情况，建议再练习{'、'.join(labels)}。" if research else f"按本次逐题评分，可以继续练习{'、'.join(labels)}。", 'items':list(matches.values()),
            'etag':b.etag(current['id'])}


# 读取正式 B 推荐并实时区分画像、证据和练习资源三类失效原因。
async def read_decision(db, actor, course, student, version=None):
    profile = await current_profile(db, actor, course, student)
    decision = await _decision_row(db, actor, course, student, version)
    if profile and profile_blocked(profile) and not decision:
        fail('STALE_PROFILE', 409)
    if not decision:
        practice = await graded_item_practice(db, actor, profile, version)
        if practice is not None:
            return practice
        if version is not None:
            fail('STALE_RECOMMENDATION', 409)
        return None
    snap = decision['payload']
    view = _decision_view(decision, snap)
    if not profile or profile_blocked(profile):
        return _stale_view(
            view,
            'profile_unavailable',
            '生成本推荐的画像当前不可用，请等待画像和推荐更新。',
        )
    changed = str(decision['profile_version_id']) != str(profile['id'])
    if changed and await same_grade_inputs(db, profile, decision['profile_version_id']):
        # Preserve the frozen decision in storage. Revalidate its pinned resource IDs
        # against today's enrolment, publication, attempt history and live evidence.
        view.update(profile_version_id=str(profile['id']), profile_version=profile['version'])
        view['reason'] = '已核对最新学习记录，原练习仍适合继续学习。'
        for key in ('evidence_refs', 'evidence_citations', 'evidence_count', 'research_reason', 'reasoning', 'version_context'):
            view.pop(key, None)
    elif changed:
        if version is None:
            fallback = await graded_item_practice(db, actor, profile)
            if fallback:
                return fallback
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
    # 同一画像重新推荐后，旧链接不能继续打开上一轮题目。
    if version is not None:
        latest = await _decision_row(db, actor, course, student, None)
        if not latest or latest['id'] != decision['id']:
            fail('STALE_RECOMMENDATION', 409)
    if 'practice_sequence' in snap:
        return await _read_sequence(db, actor, profile, snap, view, lock=version is not None)
    resources = snap['resources']
    if resources:
        visible = await live_matches(db, actor, course, snap['concept_ids'], str(profile['id']),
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


def _practice_reason(pin):
    if pin['strategy'] == 'targeted':
        if {'boundary_condition','boundary_omission'}.intersection(pin['matched_errors']):
            return '作答记录提示临界值判断需要复查，练习时请单独检查恰好相等的情况。'
        return '先梳理不同条件分别进入哪个分支，再完成专项编程题。'
    if {'syntax_error','output_format_error'}.intersection(pin['matched_errors']):
        return '请核对语法和输出格式，这类问题不代表概念未掌握。'
    if pin['strategy'] == 'foundation':
        return '相关作答中有需要复查的地方，建议先用基础题检查概念理解。'
    if pin['strategy'] == 'extension':
        return '本次基础题表现良好，可以尝试综合运用多个知识点。'
    return '现有记录还不足以判断掌握程度，可通过这道题进一步确认。'


async def _read_sequence(db, actor, profile, snap, view, *, lock):
    """只重验已选题，不用其他题替换旧推荐。"""
    from src.education.recommendation_candidates import _approved, _completed, question_key
    pins = snap['resources']
    if not pins:
        state = snap['practice_sequence']['state']
        if state == 'deferred':
            view['stable_basic'] = any(n.get('mastery_tier') == 'stable_basic'
                                       for n in snap.get('practice_plan', {}).get('needs', []))
        return {**view, 'state': state if state in ('deferred','insufficient_evidence') else 'no_content'}
    course, student = snap['course_id'], snap['student_id']
    visible = {}
    # 重开推荐时仍核对原编号，避免同代码新版本替换旧题。
    for code, point in dict.fromkeys((p['concept_id'], p['knowledge_point_id']) for p in pins):
        for item in await live_matches(db, actor, course, [code], str(profile['id']), lock=lock, point_id=point):
            visible[code, item['binding_id']] = item
    bindings = {p['binding_id'] for p in pins if (p['concept_id'], p['binding_id']) in visible}
    approved = await _approved(db, actor, course, bindings) if bindings else {}
    completed = await _completed(db, actor, course) if approved else set()
    for pin in pins:
        code, binding = pin['concept_id'], pin['binding_id']
        item = visible.get((code, binding))
        row = approved.get(binding)
        if not item or not row or any(item.get(k) != pin[k] for k in (
                'binding_version','recipient_id','resource_version_id','publication_event_id','knowledge_point_ids')):
            continue
        questions = row['questions'] or []
        matches = [(pos, q) for pos, q in enumerate(questions, 1) if q.get('item_id') == pin['item_id']]
        if len(matches) != 1:
            continue
        pos, question = matches[0]
        if question_key(question) in completed or pin['knowledge_point_id'] not in question['knowledge_point_ids']:
            continue
        # 只向学生传递可读摘要，原始引用和模型文本保留在审计快照。
        detail = {k: pin[k] for k in ('item_id','rank','primary','type','difficulty','concept_id',
                                      'learning_goal','match_relations','reason','strategy')}
        detail['position'] = pos
        path = f"/courses/{course}/students/{student}/recommendations/{view['id']}/exercises/{binding}"
        view['items'].append({**item, 'practice': detail, 'open_api_path': f"{path}?rank={pin['rank']}"})

    # 专项主练习全部失效时，不单独留下前置题。
    targets = {i['practice']['concept_id'] for i in view['items'] if i['practice']['type'] == 'code_text'}
    view['items'] = [i for i in view['items'] if i['practice']['strategy'] != 'targeted'
                     or i['practice']['concept_id'] in targets]
    missing = len(pins) - len(view['items'])
    if not view['items']:
        return _stale_view(view, 'resources_unavailable', '原有推荐题已完成或不可用，请刷新建议。',
                           unavailable_count=missing, total_count=len(pins))
    view['availability'] = dict(status='partial' if missing else 'current',
                                unavailable_count=missing, total_count=len(pins))
    return {**view, 'state': 'ready'}


async def _save_selection(db, actor, course, student, profile, task_id, refs, decision,
                          citations, live, previous=None):
    from src.education.recommendation_candidates import resolve_practice_sequence
    plan = decision['practice_plan']
    sequence = await resolve_practice_sequence(db, actor, course, plan)
    pins = sequence.pop('items')
    if previous:
        # 只在缺口减少且未丢失原目标时生成新版本。
        remaining = {o['concept_id'] for o in _gap_outcomes(sequence)}
        covered = {o['concept_id'] for o in decision['practice_sequence']['outcomes']
                   if o['state'] in ('ready', 'covered')}
        current = {o['concept_id'] for o in sequence['outcomes'] if o['state'] in ('ready', 'covered')}
        if not remaining < previous or not (covered | (previous - remaining)) <= current:
            return {'updated': False}
    dates = await b.rows(db, '''SELECT id,observed_at FROM ea.evidence_event
        WHERE org_id=:org AND course_id=:course AND student_id=:student
          AND id=ANY(CAST(:ids AS uuid[])) AND source_type='effective_grade' ''',
        org=actor.org_id, course=course, student=student, ids=list(live)) if pins else []
    observed = {str(row['id']): row['observed_at'] for row in dates}
    for pin in pins:
        refs_for_item = {eid for rid in pin['evidence_ids'] for eid in citations[rid]
                         if live[eid] == pin['knowledge_point_id']}
        if 'event_ids' in pin:
            refs_for_item &= set(pin['event_ids'])
        pin['event_ids'] = sorted(refs_for_item)
        if not refs_for_item:
            fail('UNMAPPED_EVIDENCE', 409)
        pin['grade_event_ids'] = sorted(refs_for_item.intersection(observed))
        pin['observed_at'] = sorted({observed[eid] for eid in pin['grade_event_ids']})
        pin['knowledge_point_ids'] = {pin['concept_id']: pin['knowledge_point_id']}
        pin['reason'] = _practice_reason(pin)
    decision['practice_sequence'] = sequence
    version = str(uuid4())
    receipt = {'recommendation_version_id': version, 'task_id': str(task_id)}
    snapshot = {**refs, **decision, **receipt, 'org_id': actor.org_id, 'course_id': course,
                'strategy': 'research_B', 'evidence_refs': citations, 'resources': pins}
    await b.execute(db, """INSERT INTO ea.recommendation_version
        (id,org_id,course_id,student_id,profile_version_id,method_version,task_id,provenance,state,reason)
        VALUES(:id,:org,:course,:student,:profile,:method,:task,:source,:state,:reason)""",
        id=version, org=actor.org_id, course=course, student=student, profile=profile['id'],
        method=('research-B-rematch:'+version if previous else 'research-B-v1:'+str(task_id)), task=task_id, source=profile['provenance'],
        state='ready' if pins else 'no_content', reason=decision['reason'])
    # event_ids 已按当前知识点过滤，每条依据独立落库。
    rank = 0
    for pin in pins:
        for eid in pin['event_ids']:
            rank += 1
            await b.execute(db, """INSERT INTO ea.recommendation_item
                (org_id,course_id,student_id,recommendation_version_id,rank,knowledge_point_id,
                 evidence_id,binding_id,recipient_id,reason)
                VALUES(:org,:course,:student,:version,:rank,:kp,:evidence,:binding,:recipient,:reason)""",
                org=actor.org_id, course=course, student=student, version=version, rank=rank,
                kp=live[eid], evidence=eid, binding=pin['binding_id'], recipient=pin['recipient_id'],
                reason=pin['reason'])
    await b.execute(db, """INSERT INTO ea.outbox_event(org_id,course_id,event_type,aggregate_type,
        aggregate_id,deduplication_key,payload) VALUES(:org,:course,:event,'recommendation_version',
        :version,:key,CAST(:snapshot AS jsonb))""", org=actor.org_id, course=course, event=EVENT,
        version=version, key=version if previous else str(task_id), snapshot=b.canonical(snapshot))
    return receipt


def _gap_detail(outcome):
    code, strategy = outcome['concept_id'], outcome['strategy']
    if strategy == 'extension':
        return dict(concept_id=code, question_types=['code_text'], difficulty='hard',
                    error_type=None, strategy=strategy,
                    requirement='请设计一道进阶 Java 编程题，在同一题中综合运用目标知识点和另一项知识点，附临界值样例、参考解和评分标准。')
    if strategy == 'targeted':
        types, level, focus = ['code_text'], 'standard', 'boundary_condition'
        goal = '请设计新的 Java 编程练习，重点考查边界值、等号归属及相邻值，提供边界测试样例。'
    elif strategy == 'foundation':
        types, level, focus = ['boolean', 'single_choice'], 'foundation', None
        goal = '请用基础判断题或单选题检查概念理解，避免重复原题。'
    else:
        types, level, focus = [], None, None
        goal = '请设计一道诊断练习，检查概念理解，不预设错误原因。'
    if outcome.get('v2'):
        from recommendation.profile_handoff import LABELS, difficulty
        level = difficulty(level or 'basic')
        focus = outcome.get('error_type')
        if strategy == 'diagnostic':
            types = ['boolean','single_choice','short_answer']
            if focus in ('output_format_error','syntax_error'):
                types, level = ['code_text'], 'medium'
                goal = '请设计一道轻量练习，提示学生核对语法和输出格式。'
        if focus in LABELS:
            goal = f"重点核对{LABELS[focus]}。{goal}"
    return dict(concept_id=code, question_types=types, difficulty=level,
                error_type=focus, requirement=goal, strategy=strategy)


def _refresh_gap_evidence(profile, snap, records, replacements):
    """Rebind a copy to equivalent effective grades. Never rewrite the old decision."""
    from recommendation.profile_handoff import apply_profile
    by_events = {frozenset(ids): rid for rid, ids in records.items()}
    citations = {}
    for old_ids in snap['evidence_refs'].values():
        ids = frozenset(replacements.get(old) for old in old_ids)
        if not ids or ids not in by_events:
            fail('STALE_EVIDENCE', 409)
        citations[by_events[ids]] = sorted(ids)
    original = snap['practice_plan']
    version = str(profile['id'])
    plan = dict(original, profile_version_id=version)
    if any(need.get('v2') for need in original['needs']):
        plan['needs'] = [dict(concept_id=n['concept_id']) for n in original['needs']]
        apply_profile(plan, profile, set(citations))
        if any(n.get('strategy') != old['strategy'] for n, old in zip(plan['needs'], original['needs'])):
            fail('STALE_PROFILE', 409)
    elif citations != snap['evidence_refs']:
        fail('STALE_EVIDENCE', 409)
    snap.update(previous_profile_version_id=snap['profile_version_id'], profile_version_id=version,
                profile_version=profile['version'], practice_plan=plan, evidence_refs=citations,
                research_evidence_ids=list(citations))


async def rematch_gap(db, teacher, course, student, version):
    """按最新授权重新选题，保留原任务、原决策和旧快照。"""
    from src.education.recommendation_grades import _student_actor
    from research_adapter import AdapterError
    if teacher.role != 'teacher':
        fail('SCOPE_DENIED', 403)
    for action in ('profile.read', 'intervention.write'):
        await require_course(db, teacher, course, action=action, student_id=student)
    try:
        actor = await _student_actor(db, teacher.org_id, student)
    except AdapterError:
        fail('SCOPE_DENIED', 403)
    profile = await current_profile(db, actor, course, student)
    row = await _decision_row(db, actor, course, student, None)
    if not row or str(row['id']) != str(version):
        fail('STALE_RECOMMENDATION', 409)
    if not profile or profile_blocked(profile):
        fail('STALE_PROFILE', 409)
    snap = dict(row['payload'])
    changed = str(row['profile_version_id']) != str(profile['id'])
    replacements = {}
    if changed and not await same_grade_inputs(db, profile, row['profile_version_id'], replacements=replacements):
        fail('STALE_PROFILE', 409)
    missing = {o['concept_id'] for o in _gap_outcomes(snap.get('practice_sequence', {}))}
    if not missing or not snap.get('practice_plan'):
        fail('STALE_RECOMMENDATION', 409)
    records, live = await evidence_scope(db, profile)
    if set(live) != {str(e['evidence_id']) for e in profile['evidence_manifest']}:
        fail('STALE_EVIDENCE', 409)
    if changed:
        _refresh_gap_evidence(profile, snap, records, replacements)
    if any(set(ids) != records.get(rid) or not set(ids).issubset(live)
           for rid, ids in snap['evidence_refs'].items()):
        fail('STALE_EVIDENCE', 409)
    snap['previous_recommendation_id'] = str(version)
    result = await _save_selection(db, actor, course, student, profile, row['task_id'], {},
                                   snap, snap['evidence_refs'], live, previous=missing)
    return {'updated': 'recommendation_version_id' in result}
