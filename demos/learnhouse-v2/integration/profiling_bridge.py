"""V2 PostgreSQL `ea` schema 桥接适配器。

负责在不直接修改上游 LearnHouse 业务逻辑的前提下：
1. 将 PostgreSQL `ea.submission` / `ea.grade_revision` / `ea.review_request` / `ea.note_permission`
   记录行转换为研究内容二标准领域事件（可由 profiling.ingestion 直接摄入）；
2. 将研究二生成的画像版本映射为符合 `ea.profile_version` 触发器校验规则（UUID 知识点键、
   小写状态枚举 good/bad/unknown/conflict、trigger_type 约束与来源隔离）的持久化载荷与 SQL 执行器。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from uuid import UUID, uuid4

from profiling.run_store import atomic_json, fingerprint


_VALID_EA_STATES = frozenset({'good', 'bad', 'unknown', 'conflict'})
_VALID_EA_TRIGGERS = frozenset({'grade_effective', 'grade_corrected', 'note_evidence', 'consent_revoked', 'rebuild'})
_VALID_EA_RESEARCH_STATUS = frozenset({'unknown', 'not_connected', 'unvalidated', 'observed', 'estimated', 'conflict'})
_PROFILE_READY_EVENT = 'recommendation.profile_ready'


# 生成数据库输入哈希使用的稳定紧凑 JSON。
def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


# 计算数据库任务输入的 SHA-256 指纹。
def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode('utf-8')).hexdigest()


# 校验并标准化数据库 UUID，避免把本地版本号或知识点编码误写入外键字段。
def _uuid(value: Any, field: str) -> str:
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f'{field} 必须是有效 UUID') from exc


# 校验字符串列表选项，确保目标和要求可安全进入不可变快照。
def _string_list(values: Any, field: str) -> list[str]:
    if not isinstance(values, (list, tuple)) or any(not isinstance(v, str) or not v.strip() for v in values):
        raise ValueError(f'{field} 必须是非空字符串列表')
    if len(set(values)) != len(values):
        raise ValueError(f'{field} 不允许重复')
    return list(values)


# 将 V2 生效评分行转换为画像管线可消费的标准领域事件。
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


# 将 V2 授权撤销行转换为画像失效领域事件。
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


# 将研究画像状态中的知识点编码转换为数据库 UUID。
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


# 校验画像端交付的是可用于正式推荐的完整 research_prototype。
def _validate_research_profile(profile: Mapping[str, Any], catalog: Mapping[str, Any]) -> None:
    if not isinstance(profile, Mapping) or profile.get('status') != 'completed':
        raise ValueError('画像必须是 completed 的完整 research_prototype')
    if profile.get('method_kind') != 'research_prototype':
        raise ValueError('正式画像推荐只接受 research_prototype')
    if profile.get('is_eligible_for_recommendation') is not True or profile.get('is_active', True) is not True:
        raise ValueError('画像未激活或不允许用于推荐')
    if profile.get('failed_steps'):
        raise ValueError('存在失败步骤的画像不能进入推荐')
    if not isinstance(catalog, Mapping) or not isinstance(catalog.get('version'), str):
        raise ValueError('知识目录必须包含 version')
    concepts = catalog.get('concepts')
    if not isinstance(concepts, Mapping) or not concepts:
        raise ValueError('知识目录必须包含 concepts')
    if profile.get('concepts') != concepts:
        raise ValueError('画像知识点定义必须与冻结目录完全一致')
    for field, kind in (('evidence', list), ('observations', list), ('summaries', Mapping), ('states', Mapping)):
        if not isinstance(profile.get(field), kind):
            raise ValueError(f'完整研究画像缺少 {field}')


# 建立研究证据记录、本地证据编号与数据库 evidence_event UUID 的双向索引。
def _bind_evidence(
    profile: Mapping[str, Any],
    evidence_id_by_record: Mapping[str, Any],
) -> tuple[list[dict[str, str]], dict[tuple[str, Optional[str]], str]]:
    manifest: list[dict[str, str]] = []
    lookup: dict[tuple[str, Optional[str]], str] = {}
    seen_records: set[str] = set()
    seen_database_ids: set[str] = set()
    for row in profile['evidence']:
        if not isinstance(row, Mapping) or not isinstance(row.get('record_id'), str) or not row['record_id']:
            raise ValueError('画像证据必须包含非空 record_id')
        record_id = row['record_id']
        if record_id in seen_records:
            raise ValueError(f'画像证据 record_id 重复: {record_id}')
        local_evidence_id = row.get('evidence_id')
        binding = evidence_id_by_record.get(record_id)
        if binding is None and isinstance(local_evidence_id, str):
            binding = evidence_id_by_record.get(local_evidence_id)
        if binding is None:
            raise ValueError(f'画像证据尚未映射到 ea.evidence_event: {record_id}')
        if isinstance(binding, Mapping):
            entries = list(binding.items())
            if not entries:
                raise ValueError(f'画像证据映射不能为空: {record_id}')
        else:
            entries = [(None, binding)]
        for concept_code, raw_database_id in entries:
            if concept_code is not None and concept_code not in profile['concepts']:
                raise ValueError(f'证据映射包含画像目录外知识点: {concept_code}')
            database_id = _uuid(raw_database_id, f'evidence_id[{record_id}]')
            if database_id in seen_database_ids:
                raise ValueError(f'多个画像证据不能映射到同一数据库证据: {database_id}')
            item = {'record_id': record_id, 'evidence_id': database_id}
            if concept_code is not None:
                item['concept_code'] = str(concept_code)
            manifest.append(item)
            lookup[(record_id, concept_code)] = database_id
            if isinstance(local_evidence_id, str) and local_evidence_id:
                lookup[(local_evidence_id, concept_code)] = database_id
            seen_database_ids.add(database_id)
        seen_records.add(record_id)
    return manifest, lookup


# 按知识点优先解析数据库证据，单知识点旧调用仍可使用通用映射。
def _mapped_evidence_id(
    evidence_lookup: Mapping[tuple[str, Optional[str]], str],
    local_id: Any,
    concept_code: str,
) -> Optional[str]:
    key = str(local_id)
    return evidence_lookup.get((key, concept_code)) or evidence_lookup.get((key, None))


# 严格映射画像状态中的知识点编码和证据编号，供 ea.profile_version.states 使用。
def _map_research_states(
    states: Mapping[str, Mapping[str, Any]],
    code_to_uuid: Mapping[str, str],
    evidence_lookup: Mapping[tuple[str, Optional[str]], str],
) -> dict[str, dict[str, Any]]:
    mapped: dict[str, dict[str, Any]] = {}
    for concept_code, value in states.items():
        if concept_code not in code_to_uuid:
            raise ValueError(f'知识点尚未登记到数据库: {concept_code}')
        if not isinstance(value, Mapping):
            raise ValueError(f'画像状态格式无效: {concept_code}')
        knowledge_point_id = _uuid(code_to_uuid[concept_code], f'knowledge_point_id[{concept_code}]')
        raw_state = str(value.get('state', 'unknown')).lower()
        if raw_state not in _VALID_EA_STATES:
            raise ValueError(f'画像状态枚举无效: {concept_code}={raw_state}')
        evidence_ids = []
        for local_id in value.get('evidence_ids', []):
            database_id = _mapped_evidence_id(evidence_lookup, local_id, concept_code)
            if database_id is None:
                raise ValueError(f'画像状态引用了未映射证据: {local_id}')
            if database_id not in evidence_ids:
                evidence_ids.append(database_id)
        item = {'state': raw_state, 'evidence_ids': evidence_ids}
        if value.get('reason') is not None:
            item['reason'] = str(value['reason'])
        mapped[knowledge_point_id] = item
    return mapped


# 将问题明细中的证据和知识点替换为可直接回查的数据库 UUID。
def _map_exposed_issues(
    issues: Any,
    code_to_uuid: Mapping[str, str],
    evidence_lookup: Mapping[tuple[str, Optional[str]], str],
) -> list[dict[str, Any]]:
    if not isinstance(issues, list):
        raise ValueError('exposed_issues 必须是列表')
    mapped = []
    for issue in issues:
        if not isinstance(issue, Mapping):
            raise ValueError('exposed_issues 每一项必须是对象')
        concept_code = issue.get('concept_code')
        if concept_code not in code_to_uuid:
            raise ValueError(f'问题知识点尚未登记到数据库: {concept_code}')
        local_evidence_id = issue.get('record_id') or issue.get('evidence_id')
        evidence_id = _mapped_evidence_id(evidence_lookup, local_evidence_id, concept_code)
        if evidence_id is None:
            raise ValueError(f'问题引用了未映射证据: {local_evidence_id}')
        item = deepcopy(dict(issue))
        item['evidence_id'] = evidence_id
        item['knowledge_point_id'] = _uuid(
            code_to_uuid[concept_code], f'knowledge_point_id[{concept_code}]'
        )
        mapped.append(item)
    return mapped


# 把画像和知识目录写入内容寻址私有目录，并返回可写入 research_fields 的哈希引用。
def materialize_recommendation_input(
    input_store: str | Path,
    profile: Mapping[str, Any],
    catalog: Mapping[str, Any],
    *,
    method_version: str,
    source: str,
    goal_concept_ids: tuple[str, ...] | list[str] = (),
    requirements: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    store = Path(input_store).expanduser().resolve()
    if not store.is_dir():
        raise ValueError('推荐输入目录不存在；请先创建仅服务端可访问的私有目录')
    profile_snapshot = deepcopy(dict(profile))
    catalog_snapshot = deepcopy(dict(catalog))
    profile_sha256 = fingerprint(profile_snapshot)
    catalog_sha256 = fingerprint(catalog_snapshot)
    atomic_json(store / f'{profile_sha256}.json', profile_snapshot)
    atomic_json(store / f'{catalog_sha256}.json', catalog_snapshot)
    return {
        'status': 'observed',
        'source': source,
        'method_version': method_version,
        'profile_sha256': profile_sha256,
        'catalog_sha256': catalog_sha256,
        'goal_concept_ids': _string_list(goal_concept_ids, 'goal_concept_ids'),
        'requirements': _string_list(requirements, 'requirements'),
    }


# 绑定数据库版本、知识点和证据，并生成画像落库及推荐冻结所需的完整交接包。
def prepare_research_profile_handoff(
    exported_profile: Mapping[str, Any],
    catalog: Mapping[str, Any],
    *,
    input_store: str | Path,
    profile_version_id: str,
    version: int,
    previous_profile_version_id: Optional[str] = None,
    course_id: int,
    student_id: int,
    code_to_uuid: Mapping[str, str],
    evidence_id_by_record: Mapping[str, Any],
    method_version: str,
    provenance: str,
    goal_concept_ids: tuple[str, ...] | list[str] = (),
    requirements: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    _validate_research_profile(exported_profile, catalog)
    if str(exported_profile.get('student_id')) != str(student_id):
        raise ValueError('画像 student_id 与业务学生不一致')
    if str(exported_profile.get('course_id')) != str(course_id):
        raise ValueError('画像 course_id 与业务课程不一致')
    if type(version) is not int or version < 1:
        raise ValueError('version 必须是正整数')
    database_profile_id = _uuid(profile_version_id, 'profile_version_id')
    database_previous_id = (
        _uuid(previous_profile_version_id, 'previous_profile_version_id')
        if previous_profile_version_id is not None else None
    )
    concepts = catalog['concepts']
    missing_codes = sorted(set(concepts) - set(code_to_uuid))
    if missing_codes:
        raise ValueError(f'知识点缺少数据库 UUID 映射: {missing_codes}')
    goals = _string_list(goal_concept_ids, 'goal_concept_ids')
    if not set(goals) <= set(concepts):
        raise ValueError('goal_concept_ids 包含目录外知识点')
    normalized_requirements = _string_list(requirements, 'requirements')

    manifest, evidence_lookup = _bind_evidence(exported_profile, evidence_id_by_record)
    ea_states = _map_research_states(exported_profile['states'], code_to_uuid, evidence_lookup)
    profile = deepcopy(dict(exported_profile))
    profile.pop('profile_sha256', None)
    profile.pop('version_id', None)
    profile['profile_version_id'] = database_profile_id
    profile['previous_profile_version_id'] = database_previous_id
    profile.pop('previous_version_id', None)
    profile['version'] = version
    profile['course_id'] = str(course_id)
    profile['student_id'] = str(student_id)
    profile['method_kind'] = 'research_prototype'
    profile['provenance'] = provenance
    profile['exposed_issues'] = _map_exposed_issues(
        profile.get('exposed_issues', []), code_to_uuid, evidence_lookup
    )
    for row in profile['evidence']:
        database_ids = [
            entry['evidence_id'] for entry in manifest
            if entry['record_id'] == row['record_id']
        ]
        if len(database_ids) == 1:
            row['evidence_id'] = database_ids[0]
            row.pop('evidence_ids', None)
        else:
            row.pop('evidence_id', None)
            row['evidence_ids'] = database_ids

    recommendation_input = materialize_recommendation_input(
        input_store,
        profile,
        catalog,
        method_version=method_version,
        source=profile.get('model_id') or 'profiling.version_store',
        goal_concept_ids=goals,
        requirements=normalized_requirements,
    )
    research_fields = {
        'profiling_mode': {
            'status': 'observed',
            'source': profile.get('model_id') or 'research_client',
            'method_version': method_version,
        },
        'recommendation_input': recommendation_input,
    }
    return {
        'profile': profile,
        'catalog': deepcopy(dict(catalog)),
        'evidence_manifest': manifest,
        'ea_states': ea_states,
        'research_fields': research_fields,
        'profile_sha256': recommendation_input['profile_sha256'],
        'catalog_sha256': recommendation_input['catalog_sha256'],
    }


# 构造满足 ea.profile_version 约束的参数，并允许保留研究 record_id 到数据库证据的映射。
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
    evidence_ids: Optional[list[str]],
    ea_states: Mapping[str, Mapping[str, Any]],
    research_fields: Optional[Mapping[str, Mapping[str, Any]]] = None,
    evidence_manifest: Optional[list[Mapping[str, Any]]] = None,
    profile_version_id: Optional[str] = None,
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

    if evidence_manifest is None:
        manifest = [{'evidence_id': _uuid(eid, 'evidence_id')} for eid in (evidence_ids or [])]
    else:
        manifest = []
        seen_evidence_ids = set()
        for entry in evidence_manifest:
            if not isinstance(entry, Mapping):
                raise ValueError('evidence_manifest 每一项必须是对象')
            evidence_id = _uuid(entry.get('evidence_id'), 'evidence_manifest.evidence_id')
            if evidence_id in seen_evidence_ids:
                raise ValueError(f'evidence_manifest 证据重复: {evidence_id}')
            item = {'evidence_id': evidence_id}
            if entry.get('record_id') is not None:
                if not isinstance(entry['record_id'], str) or not entry['record_id']:
                    raise ValueError('evidence_manifest.record_id 必须是非空字符串')
                item['record_id'] = entry['record_id']
            if entry.get('concept_code') is not None:
                if not isinstance(entry['concept_code'], str) or not entry['concept_code']:
                    raise ValueError('evidence_manifest.concept_code 必须是非空字符串')
                item['concept_code'] = entry['concept_code']
            manifest.append(item)
            seen_evidence_ids.add(evidence_id)
    next_ver = int(previous_version['version']) + 1 if previous_version else 1
    prev_id = str(previous_version['id']) if previous_version else None
    profile_id = _uuid(profile_version_id or uuid4(), 'profile_version_id')
    input_hash = _digest({
        'manifest': manifest,
        'trigger_event_key': trigger_event_key,
        'method_version': method_version,
        'states': ea_states,
        'research_fields': fields,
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


# 将已准备的任务和画像参数写入同一业务事务。
async def _insert_profile_rows(
    execute_fn: Callable[..., Any],
    params: Mapping[str, Any],
    *,
    service_principal_id: str,
) -> None:
    trigger_type = params['trigger_type']
    await execute_fn(
        """INSERT INTO ea.task_run(
               id, org_id, course_id, requested_by, operation, idempotency_key,
               input_hash, input_refs, result_refs, status, attempt_count, max_attempts, completed_at
           ) VALUES (
               :id, :org, :course, :actor, :op, :key,
               :hash, CAST(:input AS jsonb), CAST(:result AS jsonb), 'succeeded', 1, 1, now()
           )""",
        id=params['task_id'],
        org=params['org_id'],
        course=params['course_id'],
        actor=service_principal_id,
        op='recompute' if trigger_type in ('grade_corrected', 'consent_revoked', 'rebuild') else 'profile_update',
        key=f"profile:{params['trigger_event_key']}:{params['method_version']}",
        hash=params['input_hash'],
        input=_canonical({'trigger_type': trigger_type, 'trigger_event_key': params['trigger_event_key']}),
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


# 在画像版本成功写入后发布同事务事件，消费者只能看到已提交的完整研究画像。
async def _publish_profile_ready_event(
    execute_fn: Callable[..., Any],
    params: Mapping[str, Any],
    *,
    profile_sha256: str,
    catalog_sha256: str,
) -> None:
    payload = {
        'student_id': params['student_id'],
        'profile_version_id': params['id'],
        'version': params['version'],
        'method_kind': params['method_kind'],
        'capability_status': params['capability_status'],
        'provenance': params['provenance'],
        'profile_sha256': profile_sha256,
        'catalog_sha256': catalog_sha256,
    }
    await execute_fn(
        """INSERT INTO ea.outbox_event(
               org_id, course_id, event_type, aggregate_type, aggregate_id,
               deduplication_key, payload
           ) VALUES (
               :org, :course, :event, 'profile_version', :profile, :key, CAST(:payload AS jsonb)
           ) ON CONFLICT (org_id,event_type,deduplication_key) DO NOTHING""",
        org=params['org_id'],
        course=params['course_id'],
        event=_PROFILE_READY_EVENT,
        profile=params['id'],
        key=params['id'],
        payload=_canonical(payload),
    )


# 在 V2 事务中持久化普通画像版本，保留现有规则统计调用方式。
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

    await _insert_profile_rows(execute_fn, params, service_principal_id=service_principal_id)
    return params


# 原子编排完整研究画像、UUID 映射、内容寻址快照与 research_fields 哈希落库。
async def persist_research_profile_to_ea(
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
    method_version: str,
    provenance: str,
    exported_profile: Mapping[str, Any],
    catalog: Mapping[str, Any],
    code_to_uuid: Mapping[str, str],
    evidence_id_by_record: Mapping[str, Any],
    input_store: str | Path,
    goal_concept_ids: tuple[str, ...] | list[str] = (),
    requirements: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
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

    previous = await one_fn(
        """SELECT id, version FROM ea.profile_version
           WHERE org_id=:org AND course_id=:course AND student_id=:student
           ORDER BY version DESC LIMIT 1 FOR UPDATE""",
        org=org_id,
        course=course_id,
        student=student_id,
    )
    profile_version_id = str(uuid4())
    version = int(previous['version']) + 1 if previous else 1
    handoff = prepare_research_profile_handoff(
        exported_profile,
        catalog,
        input_store=input_store,
        profile_version_id=profile_version_id,
        version=version,
        previous_profile_version_id=str(previous['id']) if previous else None,
        course_id=course_id,
        student_id=student_id,
        code_to_uuid=code_to_uuid,
        evidence_id_by_record=evidence_id_by_record,
        method_version=method_version,
        provenance=provenance,
        goal_concept_ids=goal_concept_ids,
        requirements=requirements,
    )
    params = build_ea_profile_insert_params(
        org_id=org_id,
        course_id=course_id,
        student_id=student_id,
        previous_version=previous,
        trigger_type=trigger_type,
        trigger_event_key=trigger_event_key,
        trigger_grade_id=trigger_grade_id,
        task_id=str(uuid4()),
        method_kind='research_prototype',
        capability_status='connected',
        method_version=method_version,
        provenance=provenance,
        evidence_ids=None,
        evidence_manifest=handoff['evidence_manifest'],
        ea_states=handoff['ea_states'],
        research_fields=handoff['research_fields'],
        profile_version_id=profile_version_id,
    )
    await _insert_profile_rows(execute_fn, params, service_principal_id=service_principal_id)
    await _publish_profile_ready_event(
        execute_fn,
        params,
        profile_sha256=handoff['profile_sha256'],
        catalog_sha256=handoff['catalog_sha256'],
    )
    return {
        **params,
        'profile_sha256': handoff['profile_sha256'],
        'catalog_sha256': handoff['catalog_sha256'],
    }
