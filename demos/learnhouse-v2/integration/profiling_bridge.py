"""V2 PostgreSQL `ea` schema 桥接适配器。

负责在不直接修改上游 LearnHouse 业务逻辑的前提下：
1. 将 PostgreSQL `ea.submission` / `ea.grade_revision` / `ea.review_request` / `ea.note_permission`
   记录行转换为研究内容二标准领域事件（可由 profiling.ingestion 直接摄入）；
2. 将研究二生成的画像版本映射为符合 `ea.profile_version` 触发器校验规则（UUID 知识点键、
   小写状态枚举 good/bad/unknown/conflict、trigger_type 约束与来源隔离）的持久化载荷与 SQL 执行器。
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Callable, Mapping, Optional
from uuid import uuid4


_VALID_EA_STATES = frozenset({'good', 'bad', 'unknown', 'conflict'})
_VALID_EA_TRIGGERS = frozenset({'grade_effective', 'grade_corrected', 'note_evidence', 'consent_revoked', 'rebuild'})
_VALID_EA_RESEARCH_STATUS = frozenset({'unknown', 'not_connected', 'unvalidated', 'observed', 'estimated', 'conflict'})


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode('utf-8')).hexdigest()


def build_v2_event_from_grade_revision(
    *,
    org_id: int | str,
    course_id: int | str,
    student_id: int | str,
    submission_row: Mapping[str, Any],
    grade_revision_row: Mapping[str, Any],
    evaluation_row: Mapping[str, Any],
    resource_version_row: Mapping[str, Any],
    previous_grade_revision_id: Optional[str] = None,
) -> dict[str, Any]:
    """从 V2 `ea` 业务表记录构造标准领域事件载荷。"""
    rev_num = int(grade_revision_row.get('revision', 1))
    is_correction = rev_num > 1 or bool(grade_revision_row.get('supersedes_id') or previous_grade_revision_id)
    event_type = 'grade.corrected' if is_correction else 'grade.effective'

    observed_at = grade_revision_row.get('created_at')
    if isinstance(observed_at, datetime):
        ts = observed_at.astimezone(timezone.utc).isoformat()
    else:
        ts = str(observed_at or datetime.now(timezone.utc).isoformat())

    content = resource_version_row.get('content') or {}
    questions = content.get('questions') or []
    kp_ids = [str(k) for k in content.get('knowledge_point_ids', [])]
    q_types = {q.get('item_id'): q.get('type') for q in questions if isinstance(q, dict)}
    if 'code_text' in q_types.values() or 'code' in q_types.values():
        question_type = 'code_text'
        evidence_kind = 'code_submission'
    elif set(q_types.values()) <= {'boolean', 'single_choice'} and q_types:
        question_type = 'boolean'
        evidence_kind = 'boolean_choice'
    else:
        question_type = 'short_answer'
        evidence_kind = 'teacher_grade'

    grade_id = str(grade_revision_row['id'])
    sub_id = str(submission_row['id'])
    score = float(evaluation_row['score'])
    max_score = float(evaluation_row['maximum_score'])
    j_source = str(evaluation_row.get('source', 'teacher'))
    if j_source not in ('rule', 'teacher', 'model', 'self_report'):
        j_source = 'teacher'

    graded_by = str(grade_revision_row.get('actor_id') or evaluation_row.get('actor_id') or 'system')
    payload: dict[str, Any] = {
        'submission_id': sub_id,
        'grade_revision_id': grade_id,
        'problem_id': str(resource_version_row.get('resource_id') or submission_row.get('resource_version_id') or sub_id),
        'resource_version_id': str(submission_row.get('resource_version_id') or resource_version_row.get('id') or ''),
        'question_version': int(resource_version_row.get('version', 1)),
        'question_content': content,
        'answer_snapshot': submission_row.get('answer_snapshot', {}),
        'question_type': question_type,
        'evidence_kind': evidence_kind,
        'judgment_source': j_source,
        'knowledge_point_ids': kp_ids,
        'reason': grade_revision_row.get('reason') or 'V2 评分生效',
        'effective_grade': {
            'score': score,
            'max_score': max_score,
            'status': 'effective',
            'graded_by': graded_by,
            'graded_at': ts,
        },
    }
    if is_correction:
        payload['revised_grade'] = payload['effective_grade']
        prev_id = grade_revision_row.get('supersedes_id') or previous_grade_revision_id
        if prev_id:
            payload['supersedes_grade_id'] = str(prev_id)

    return {
        'event_id': f'v2_grade_{grade_id}',
        'source_event_key': f'grade:{grade_id}',
        'event_type': event_type,
        'org_id': str(org_id),
        'course_id': str(course_id),
        'student_id': str(student_id),
        'timestamp': ts,
        'data_provenance': str(submission_row.get('provenance', 'demo')),
        'payload': payload,
        'provenance': {
            'resource_id': str(resource_version_row.get('resource_id') or ''),
            'version': int(resource_version_row.get('version', 1)),
            'operator_id': graded_by,
        },
    }


def build_v2_event_from_consent_revocation(
    *,
    org_id: int | str,
    course_id: int | str,
    student_id: int | str,
    note_permission_row: Mapping[str, Any],
    revoked_record_ids: Optional[list[str]] = None,
) -> dict[str, Any]:
    """从 V2 `ea.note_permission` 撤销行构造研究二撤权事件载荷。"""
    perm_id = str(note_permission_row['id'])
    revoked_at = note_permission_row.get('revoked_at') or datetime.now(timezone.utc).isoformat()
    if isinstance(revoked_at, datetime):
        ts = revoked_at.astimezone(timezone.utc).isoformat()
    else:
        ts = str(revoked_at)

    return {
        'event_id': f'v2_consent_revoked_{perm_id}',
        'source_event_key': f'consent_revoked:{perm_id}',
        'event_type': 'consent.revoked',
        'org_id': str(org_id),
        'course_id': str(course_id),
        'student_id': str(student_id),
        'timestamp': ts,
        'data_provenance': 'real',
        'payload': {
            'note_permission_id': perm_id,
            'note_id': str(note_permission_row.get('note_id', '')),
            'purpose': str(note_permission_row.get('purpose', 'profile_use')),
            'revoked_record_ids': list(revoked_record_ids or []),
            'reason': '学生撤销笔记画像使用授权',
        },
        'provenance': {
            'operator_id': str(student_id),
            'version': int(note_permission_row.get('consent_revision', 1)),
        },
    }


def map_states_to_ea_uuids(
    states: Mapping[str, Mapping[str, Any]],
    code_to_uuid: Mapping[str, str],
) -> dict[str, dict[str, Any]]:
    """将研究原型的知识点编码键和状态大小写映射为符合 PostgreSQL `ea.validate_profile()` 的格式。"""
    mapped: dict[str, dict[str, Any]] = {}
    for kp_key, val in states.items():
        kp_uuid = code_to_uuid.get(kp_key, kp_key)
        raw_state = str(val.get('state', 'unknown')).lower()
        if raw_state not in _VALID_EA_STATES:
            raw_state = 'unknown'
        item = {
            'state': raw_state,
            'evidence_ids': [str(e) for e in val.get('evidence_ids', [])],
        }
        if 'reason' in val:
            item['reason'] = str(val['reason'])
        mapped[str(kp_uuid)] = item
    return mapped


def build_ea_profile_insert_params(
    *,
    org_id: int,
    course_id: int,
    student_id: int,
    previous_version: Optional[Mapping[str, Any]],
    trigger_type: str,
    trigger_event_key: str,
    trigger_grade_id: Optional[str],
    task_id: str,
    method_kind: str,
    capability_status: str,
    method_version: str,
    provenance: str,
    evidence_ids: list[str],
    ea_states: Mapping[str, Mapping[str, Any]],
    research_fields: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> dict[str, Any]:
    """构造严格满足 `ea.profile_version` 约束的插入参数字典。"""
    if trigger_type not in _VALID_EA_TRIGGERS:
        raise ValueError(f'非法 trigger_type: {trigger_type}')
    if trigger_type in ('grade_effective', 'grade_corrected') and not trigger_grade_id:
        raise ValueError(f'trigger_type={trigger_type} 必须提供 trigger_grade_id')
    if trigger_type in ('note_evidence', 'consent_revoked', 'rebuild') and trigger_grade_id is not None:
        raise ValueError(f'trigger_type={trigger_type} 不允许设置 trigger_grade_id')

    fields = dict(research_fields or {})
    if method_kind == 'rule_statistics' and fields:
        raise ValueError('rule_statistics 模式下 research_fields 必须为空')
    for fval in fields.values():
        if not isinstance(fval, Mapping) or not ({'status', 'source', 'method_version'} <= set(fval)):
            raise ValueError('research_fields 每项必须包含 status, source, method_version')
        if fval['status'] not in _VALID_EA_RESEARCH_STATUS:
            raise ValueError(f'非法 research_fields status: {fval["status"]}')

    manifest = [{'evidence_id': str(eid)} for eid in evidence_ids]
    next_ver = int(previous_version['version']) + 1 if previous_version else 1
    prev_id = str(previous_version['id']) if previous_version else None
    profile_id = str(uuid4())
    input_hash = _digest({
        'manifest': manifest,
        'trigger_event_key': trigger_event_key,
        'method_version': method_version,
        'states': ea_states,
    })

    return {
        'id': profile_id,
        'org_id': int(org_id),
        'course_id': int(course_id),
        'student_id': int(student_id),
        'version': next_ver,
        'previous_version_id': prev_id,
        'trigger_type': trigger_type,
        'trigger_event_key': trigger_event_key,
        'trigger_grade_id': trigger_grade_id,
        'task_id': str(task_id),
        'method_kind': method_kind,
        'capability_status': capability_status,
        'method_version': method_version,
        'provenance': provenance,
        'evidence_manifest': _canonical(manifest),
        'states': _canonical(ea_states),
        'research_fields': _canonical(fields),
        'input_hash': input_hash,
    }


async def persist_profile_version_to_ea(
    execute_fn: Callable[..., Any],
    one_fn: Callable[..., Any],
    *,
    org_id: int,
    course_id: int,
    student_id: int,
    trigger_type: str,
    trigger_event_key: str,
    trigger_grade_id: Optional[str],
    service_principal_id: str,
    method_kind: str,
    capability_status: str,
    method_version: str,
    provenance: str,
    evidence_ids: list[str],
    ea_states: Mapping[str, Mapping[str, Any]],
    research_fields: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> dict[str, Any]:
    """在 V2 PostgreSQL 事务中锁定学生课程链并幂等写入 `ea.task_run` + `ea.profile_version`。

    通过注入 `execute_fn` 与 `one_fn` 解耦 SQLAlchemy 运行时，方便在线接入和离线单测。
    """
    await execute_fn(
        'SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))',
        key=f'profile:{org_id}:{course_id}:{student_id}',
    )

    existing = await one_fn(
        """SELECT * FROM ea.profile_version
           WHERE org_id=:org AND course_id=:course AND student_id=:student
             AND trigger_event_key=:key AND method_version=:mv""",
        org=org_id,
        course=course_id,
        student=student_id,
        key=trigger_event_key,
        mv=method_version,
    )
    if existing is not None:
        return dict(existing)

    prev = await one_fn(
        """SELECT id, version FROM ea.profile_version
           WHERE org_id=:org AND course_id=:course AND student_id=:student
           ORDER BY version DESC LIMIT 1 FOR UPDATE""",
        org=org_id,
        course=course_id,
        student=student_id,
    )

    task_id = str(uuid4())
    params = build_ea_profile_insert_params(
        org_id=org_id,
        course_id=course_id,
        student_id=student_id,
        previous_version=prev,
        trigger_type=trigger_type,
        trigger_event_key=trigger_event_key,
        trigger_grade_id=trigger_grade_id,
        task_id=task_id,
        method_kind=method_kind,
        capability_status=capability_status,
        method_version=method_version,
        provenance=provenance,
        evidence_ids=evidence_ids,
        ea_states=ea_states,
        research_fields=research_fields,
    )

    await execute_fn(
        """INSERT INTO ea.task_run(
               id, org_id, course_id, requested_by, operation, idempotency_key,
               input_hash, input_refs, result_refs, status, attempt_count, max_attempts, completed_at
           ) VALUES (
               :id, :org, :course, :actor, :op, :key,
               :hash, CAST(:input AS jsonb), CAST(:result AS jsonb), 'succeeded', 1, 1, now()
           )""",
        id=task_id,
        org=org_id,
        course=course_id,
        actor=service_principal_id,
        op='recompute' if trigger_type in ('grade_corrected', 'consent_revoked', 'rebuild') else 'profile_update',
        key=f'profile:{trigger_event_key}:{method_version}',
        hash=params['input_hash'],
        input=_canonical({'trigger_type': trigger_type, 'trigger_event_key': trigger_event_key}),
        result=_canonical({'profile_version_id': params['id'], 'version': params['version']}),
    )

    await execute_fn(
        """INSERT INTO ea.profile_version(
               id, org_id, course_id, student_id, version, previous_version_id,
               trigger_type, trigger_event_key, trigger_grade_id, task_id,
               method_kind, capability_status, method_version, provenance,
               evidence_manifest, states, research_fields, input_hash
           ) VALUES (
               :id, :org_id, :course_id, :student_id, :version, :previous_version_id,
               :trigger_type, :trigger_event_key, :trigger_grade_id, :task_id,
               :method_kind, :capability_status, :method_version, :provenance,
               CAST(:evidence_manifest AS jsonb), CAST(:states AS jsonb), CAST(:research_fields AS jsonb), :input_hash
           )""",
        **params,
    )
    return params
