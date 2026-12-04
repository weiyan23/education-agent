"""真实学习事件摄入与标准化模块。

负责将 LearnHouse V2 领域事件（如提交接收、规则评分、教师批阅/改分、复核裁决、
权限或笔记同意撤销）以及本地工作台提交回执（submission-receipt-v1）标准化为
研究内容二统一的 LearningEvent 与合规 EvidencePacket，并执行来源隔离与
V2 PostgreSQL `ea` schema 字段枚举一致性映射。
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
import json

from .events import (
    ALLOWED_EVENT_TYPES,
    EVENT_ACCESS_GRANTED,
    EVENT_ACCESS_REVOKED,
    EVENT_AUTO_GRADED,
    EVENT_GRADE_REVISED,
    EVENT_RECHECK_REQUESTED,
    EVENT_RECHECK_RESOLVED,
    EVENT_SUBMISSION_RECEIVED,
    EVENT_TEACHER_GRADED,
    create_learning_event,
    validate_learning_event,
)
from .evidence import (
    ALLOWED_EVIDENCE_KINDS,
    create_evidence_packet,
    validate_effective_grade,
    validate_learning_evidence,
    validate_timestamp,
)
from .run_store import fingerprint


# 允许的数据来源标记（严格对齐 ea.evidence_event 与 ea.profile_version 约束）
ALLOWED_REAL_PROVENANCES = frozenset({'real', 'demo'})
REJECTED_TEST_PROVENANCES = frozenset({'simulated', 'test_fixture', 'synthetic_example'})
ALL_PROVENANCES = ALLOWED_REAL_PROVENANCES | frozenset({'manual_example', 'simulated'})

# 研究二事件到 ea.profile_version.trigger_type 枚举映射
EA_TRIGGER_TYPES = frozenset({
    'grade_effective',
    'grade_corrected',
    'note_evidence',
    'consent_revoked',
    'rebuild',
})

# V2 领域事件名到研究二标准化事件类型的基础映射
V2_DOMAIN_EVENT_MAP = {
    'submission.accepted': EVENT_SUBMISSION_RECEIVED,
    'grade.effective': EVENT_TEACHER_GRADED,
    'grade.auto_effective': EVENT_AUTO_GRADED,
    'grade.corrected': EVENT_GRADE_REVISED,
    'review.requested': EVENT_RECHECK_REQUESTED,
    'review.resolved': EVENT_RECHECK_RESOLVED,
    'access.granted': EVENT_ACCESS_GRANTED,
    'access.revoked': EVENT_ACCESS_REVOKED,
    'consent.revoked': EVENT_ACCESS_REVOKED,
    'note.consented': EVENT_SUBMISSION_RECEIVED,
}

# 状态枚举双向映射：研究原型 (Good/Bad/Unknown) <-> ea.profile_version (good/bad/unknown/conflict)
_PROTOTYPE_TO_EA_STATE = {
    'Good': 'good',
    'Bad': 'bad',
    'Unknown': 'unknown',
    'no_observation': 'unknown',
    'conflict': 'conflict',
}
_EA_TO_PROTOTYPE_STATE = {
    'good': 'Good',
    'bad': 'Bad',
    'unknown': 'Unknown',
    'conflict': 'conflict',
}


class IngestionError(ValueError):
    """事件摄入或来源边界校验失败异常。"""


@dataclass(frozen=True)
class IngestedEventBundle:
    """标准化摄入产物包，供版本持久化仓库与管线统一消费。"""

    org_id: str
    course_id: str
    student_id: str
    source_event_key: str
    provenance: str
    source_type: str
    judgment_source: str
    trigger_type: str
    learning_event: dict[str, Any]
    evidence_packet: Optional[dict[str, Any]]
    knowledge_point_ids: tuple[str, ...]
    invalidated_record_ids: tuple[str, ...]
    trigger_grade_id: Optional[str] = None
    requires_invalidation: bool = False
    is_executable_code: bool = False


def to_ea_state(state: str) -> str:
    """将研究原型状态（Good/Bad/Unknown）转换为 PostgreSQL ea.profile_version 允许的小写枚举。"""
    if state not in _PROTOTYPE_TO_EA_STATE:
        raise IngestionError(f'不支持的知识状态枚举: {state}')
    return _PROTOTYPE_TO_EA_STATE[state]


def from_ea_state(ea_state: str) -> str:
    """将 PostgreSQL ea.profile_version 小写状态枚举还原为研究原型状态。"""
    if ea_state not in _EA_TO_PROTOTYPE_STATE:
        raise IngestionError(f'不支持的 ea 状态枚举: {ea_state}')
    return _EA_TO_PROTOTYPE_STATE[ea_state]


def to_ea_trigger_type(event_type: str, *, payload: Optional[dict[str, Any]] = None) -> str:
    """将研究二标准事件类型精确映射为 ea.profile_version.trigger_type 约束枚举。"""
    payload = payload or {}
    if event_type in (EVENT_AUTO_GRADED, EVENT_TEACHER_GRADED):
        return 'grade_effective'
    if event_type == EVENT_GRADE_REVISED:
        return 'grade_corrected'
    if event_type == EVENT_RECHECK_RESOLVED:
        decision = payload.get('decision')
        return 'grade_corrected' if decision in ('revise', 'revised') else 'rebuild'
    if event_type == EVENT_ACCESS_REVOKED:
        return 'consent_revoked'
    if event_type == EVENT_SUBMISSION_RECEIVED and payload.get('source_type') == 'consented_note':
        return 'note_evidence'
    return 'rebuild'


def normalize_provenance(raw_provenance: Any, *, allow_simulated: bool = False) -> str:
    """校验并规范化数据来源标记，默认拒绝模拟/测试夹具进入真实学习链路。"""
    if isinstance(raw_provenance, dict):
        prov = raw_provenance.get('data_provenance') or raw_provenance.get('provenance') or 'real'
    else:
        prov = raw_provenance or 'real'
    if not isinstance(prov, str) or not prov.strip():
        raise IngestionError('provenance 必须为非空字符串')
    prov = prov.strip()
    if prov in REJECTED_TEST_PROVENANCES:
        if not allow_simulated or prov in ('test_fixture', 'synthetic_example'):
            raise IngestionError(f'来源隔离拦截：不允许将 {prov} 来源数据纳入真实学习事件链路')
    if prov not in ALL_PROVENANCES:
        raise IngestionError(f'未知的数据来源标识: {prov}')
    return prov


def _coerce_id(value: Any, name: str) -> str:
    """统一将整型或 UUID/字符串标识规范为非空字符串。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise IngestionError(f'缺少必要标识字段: {name}')
    return str(value).strip()


def _infer_evidence_kind(payload: dict[str, Any]) -> str:
    """根据作答载荷精准识别题型证据类别，禁止把客观题或文本评分伪装为可执行 Java 代码。"""
    explicit = payload.get('evidence_kind')
    if explicit is not None:
        if explicit not in ALLOWED_EVIDENCE_KINDS:
            raise IngestionError(f'非法的 evidence_kind: {explicit}')
        return explicit
    question_type = payload.get('question_type')
    if question_type in ('boolean', 'single_choice'):
        return 'boolean_choice'
    if payload.get('judgment_source') == 'teacher' and not payload.get('program'):
        return 'teacher_grade'
    return 'code_submission'


def _serialize_non_code_answer(payload: dict[str, Any], evidence_kind: str) -> str:
    """为非代码题型生成可校验摘要文本，明确标注不可作为 Java 程序执行。"""
    if isinstance(payload.get('program'), str) and payload['program'].strip() and evidence_kind == 'code_submission':
        return payload['program']
    answer_snapshot = payload.get('answer_snapshot')
    if answer_snapshot is not None:
        return json.dumps(
            {
                'non_executable_answer_kind': evidence_kind,
                'answer_snapshot': answer_snapshot,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    if 'score' in payload or 'revised_grade' in payload or 'effective_grade' in payload:
        return json.dumps(
            {
                'non_executable_answer_kind': evidence_kind,
                'grade_summary': payload.get('revised_grade') or payload.get('effective_grade') or {
                    'score': payload.get('score'),
                    'max_score': payload.get('max_score') or payload.get('maximum_score'),
                },
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    raise IngestionError('缺少学生作答快照或评分证据内容')


def _build_grade_dict(payload: dict[str, Any], timestamp: str) -> Optional[dict[str, Any]]:
    """从事件载荷中提取并校验标准 effective_grade 结构。"""
    candidate = payload.get('revised_grade') or payload.get('effective_grade')
    if candidate is None and 'score' in payload and ('max_score' in payload or 'maximum_score' in payload):
        candidate = {
            'score': float(payload['score']),
            'max_score': float(payload.get('max_score', payload.get('maximum_score'))),
            'status': payload.get('grade_status', 'effective'),
            'graded_by': _coerce_id(payload.get('graded_by') or payload.get('operator_id') or 'system', 'graded_by'),
            'graded_at': payload.get('graded_at') or timestamp,
        }
    if candidate is None:
        return None
    normalized = deepcopy(candidate)
    if 'max_score' not in normalized and 'maximum_score' in normalized:
        normalized['max_score'] = normalized.pop('maximum_score')
    validate_effective_grade(normalized)
    return normalized


def ingest_v2_domain_event(
    raw_event: dict[str, Any],
    *,
    allow_simulated: bool = False,
) -> IngestedEventBundle:
    """将 V2 领域事件或标准化事件字典摄入并转换为 IngestedEventBundle。

    支持事件形态：
    1. LearnHouse V2 域事件：event_type 为 `submission.accepted`、`grade.effective`、
       `grade.corrected`、`review.requested`、`review.resolved`、`access.revoked`、`consent.revoked` 等；
    2. 已遵循研究二契约的 LearningEvent 字典（8 种标准 event_type）。
    """
    if not isinstance(raw_event, dict):
        raise IngestionError('事件必须为字典对象')

    raw_type = _coerce_id(raw_event.get('event_type'), 'event_type')
    payload = deepcopy(raw_event.get('payload') or {})
    if not isinstance(payload, dict):
        raise IngestionError('payload 必须为字典')

    # 解析标准事件类型
    if raw_type in V2_DOMAIN_EVENT_MAP:
        event_type = V2_DOMAIN_EVENT_MAP[raw_type]
        if raw_type == 'grade.effective' and payload.get('judgment_source') == 'rule':
            event_type = EVENT_AUTO_GRADED
    elif raw_type in ALLOWED_EVENT_TYPES:
        event_type = raw_type
    else:
        raise IngestionError(f'不支持的事件类型: {raw_type}')

    org_id = _coerce_id(raw_event.get('org_id', payload.get('org_id', 'default')), 'org_id')
    course_id = _coerce_id(raw_event.get('course_id', payload.get('course_id')), 'course_id')
    student_id = _coerce_id(raw_event.get('student_id', payload.get('student_id')), 'student_id')
    timestamp = raw_event.get('timestamp') or raw_event.get('occurred_at')
    if not timestamp:
        raise IngestionError('事件缺少带时区的 timestamp')
    validate_timestamp(timestamp)

    raw_prov = raw_event.get('provenance')
    if isinstance(raw_prov, dict):
        prov_meta = deepcopy(raw_prov)
        data_provenance = normalize_provenance(raw_event.get('data_provenance') or prov_meta, allow_simulated=allow_simulated)
    else:
        prov_meta = {'operator_id': _coerce_id(payload.get('operator_id') or 'system', 'operator_id')}
        data_provenance = normalize_provenance(raw_event.get('data_provenance') or raw_prov, allow_simulated=allow_simulated)

    source_event_key = _coerce_id(
        raw_event.get('source_event_key')
        or raw_event.get('deduplication_key')
        or raw_event.get('event_id')
        or f'{event_type}:{student_id}:{course_id}:{fingerprint([raw_type, payload, timestamp])[:16]}',
        'source_event_key',
    )

    event_id = raw_event.get('event_id')
    learning_event = create_learning_event(
        event_type=event_type,
        student_id=student_id,
        course_id=course_id,
        payload=payload,
        provenance=prov_meta,
        timestamp=timestamp,
        event_id=str(event_id) if event_id else None,
    )
    validate_learning_event(learning_event)

    kp_raw = payload.get('knowledge_point_ids') or payload.get('concept_ids') or []
    knowledge_point_ids = tuple(str(k) for k in kp_raw)

    # 判断证据类型与来源字段
    judgment_source = payload.get('judgment_source')
    if not judgment_source:
        if event_type == EVENT_AUTO_GRADED:
            judgment_source = 'rule'
        elif event_type in (EVENT_TEACHER_GRADED, EVENT_GRADE_REVISED, EVENT_RECHECK_RESOLVED):
            judgment_source = 'teacher'
        else:
            judgment_source = 'self_report'

    source_type = payload.get('source_type')
    if not source_type:
        if event_type in (EVENT_AUTO_GRADED, EVENT_TEACHER_GRADED, EVENT_GRADE_REVISED) or (
            event_type == EVENT_RECHECK_RESOLVED and payload.get('decision') in ('revise', 'revised')
        ):
            source_type = 'effective_grade'
        elif raw_type == 'note.consented':
            source_type = 'consented_note'
        else:
            source_type = 'observation'

    trigger_type = to_ea_trigger_type(event_type, payload=payload)
    trigger_grade_id = payload.get('grade_revision_id') or payload.get('trigger_grade_id')
    if trigger_grade_id is not None:
        trigger_grade_id = str(trigger_grade_id)

    # 判断是否需要触发旧画像/旧证据失效
    requires_invalidation = (
        event_type in (EVENT_GRADE_REVISED, EVENT_ACCESS_REVOKED)
        or (event_type == EVENT_RECHECK_RESOLVED and payload.get('decision') in ('revise', 'revised'))
    )

    invalidated_ids: list[str] = []
    if requires_invalidation:
        for key in ('supersedes_record_id', 'revoked_record_id', 'target_record_id'):
            if payload.get(key):
                invalidated_ids.append(str(payload[key]))
        if isinstance(payload.get('revoked_record_ids'), list):
            invalidated_ids.extend(str(x) for x in payload['revoked_record_ids'] if x)
        if not invalidated_ids and payload.get('record_id'):
            invalidated_ids.append(str(payload['record_id']))
        elif not invalidated_ids and payload.get('submission_id'):
            invalidated_ids.append('submission:' + fingerprint([student_id, str(payload['submission_id'])]))

    # 对会产生或更新学生作答/评分证据的事件构造 EvidencePacket
    evidence_packet: Optional[dict[str, Any]] = None
    is_executable_code = False

    should_build_packet = event_type in (
        EVENT_SUBMISSION_RECEIVED,
        EVENT_AUTO_GRADED,
        EVENT_TEACHER_GRADED,
        EVENT_GRADE_REVISED,
    ) or (event_type == EVENT_RECHECK_RESOLVED and payload.get('decision') in ('revise', 'revised'))

    if should_build_packet and ('submission_id' in payload or 'program' in payload or 'answer_snapshot' in payload):
        evidence_kind = _infer_evidence_kind(payload)
        is_executable_code = evidence_kind == 'code_submission'
        answer_text = _serialize_non_code_answer(payload, evidence_kind)
        question_raw = payload.get('question') or payload.get('question_content') or {'problem_id': payload.get('problem_id', 'unknown')}
        question_text = question_raw if isinstance(question_raw, str) else json.dumps(question_raw, ensure_ascii=False, sort_keys=True)
        problem_id = _coerce_id(payload.get('problem_id') or payload.get('question_id') or payload.get('resource_version_id') or 'assignment_item', 'problem_id')
        submission_id = _coerce_id(payload.get('submission_id') or source_event_key, 'submission_id')
        if event_type in (EVENT_GRADE_REVISED, EVENT_RECHECK_RESOLVED) and payload.get('grade_revision_id'):
            # 改分后继证据使用独立的修订提交编号，保持历史旧记录不可变
            effective_sub_id = f"{submission_id}:rev:{payload['grade_revision_id']}"
        else:
            effective_sub_id = submission_id

        effective_grade = _build_grade_dict(payload, timestamp)
        question_version = int(payload.get('question_version') or prov_meta.get('version') or 1)
        evidence_packet = create_evidence_packet(
            student_id=student_id,
            problem_id=problem_id,
            program=answer_text,
            question=question_text,
            submission_id=effective_sub_id,
            origin='student',
            evidence_kind=evidence_kind,
            effective_grade=effective_grade,
            received_at=timestamp,
            submitted_at=payload.get('submitted_at') or timestamp,
            generation_run_id=str(payload.get('generation_run_id') or payload.get('binding_id') or 'v2_domain_intake'),
            question_version=question_version,
        )
        # 附加业务元信息但不破坏核心字段绑定校验
        evidence_packet['course_id'] = course_id
        evidence_packet['data_provenance'] = data_provenance
        evidence_packet['source_type'] = source_type
        evidence_packet['judgment_source'] = judgment_source
        evidence_packet['knowledge_point_ids'] = list(knowledge_point_ids)
        evidence_packet['is_executable_code'] = is_executable_code
        if invalidated_ids:
            evidence_packet['supersedes_record_id'] = invalidated_ids[0]
        validate_learning_evidence(evidence_packet, student_id)

    return IngestedEventBundle(
        org_id=org_id,
        course_id=course_id,
        student_id=student_id,
        source_event_key=source_event_key,
        provenance=data_provenance,
        source_type=source_type,
        judgment_source=judgment_source,
        trigger_type=trigger_type,
        learning_event=learning_event,
        evidence_packet=evidence_packet,
        knowledge_point_ids=knowledge_point_ids,
        invalidated_record_ids=tuple(dict.fromkeys(invalidated_ids)),
        trigger_grade_id=trigger_grade_id,
        requires_invalidation=requires_invalidation,
        is_executable_code=is_executable_code,
    )


def ingest_submission_receipt(
    receipt_or_path: dict[str, Any] | str | Path,
    *,
    course_id: str = 'java_basics',
    org_id: str = 'default',
    effective_grade: Optional[dict[str, Any]] = None,
    knowledge_point_ids: tuple[str, ...] = (),
) -> IngestedEventBundle:
    """摄入本地工作台生成的 submission-receipt-v1 提交回执。

    严格校验证据资格与来源，拒绝 test_fixture 混入真实学生画像。
    """
    if isinstance(receipt_or_path, (str, Path)):
        p = Path(receipt_or_path)
        if p.is_dir():
            p = p / 'submission.json'
        if not p.is_file():
            raise IngestionError(f'提交回执文件不存在: {p}')
        receipt = json.loads(p.read_text(encoding='utf-8-sig'))
    elif isinstance(receipt_or_path, dict):
        receipt = deepcopy(receipt_or_path)
    else:
        raise IngestionError('receipt_or_path 必须为字典或路径')

    if receipt.get('schema') != 'submission-receipt-v1':
        raise IngestionError('仅支持 submission-receipt-v1 格式回执')
    if not receipt.get('learning_evidence_eligible'):
        raise IngestionError('来源隔离拦截：test_fixture 或非真实提交不得进入学生学习画像')

    evidence = deepcopy(receipt.get('evidence'))
    if not isinstance(evidence, dict):
        raise IngestionError('提交回执缺少 evidence 字段')
    student_id = _coerce_id(evidence.get('student_id'), 'student_id')
    validate_learning_evidence(evidence, student_id)

    received_at = receipt.get('received_at') or evidence.get('submission', {}).get('received_at')
    validate_timestamp(received_at)

    if effective_grade is not None:
        validate_effective_grade(effective_grade)
        evidence['effective_grade'] = deepcopy(effective_grade)
    evidence.setdefault('evidence_kind', 'code_submission')
    evidence.setdefault('lifecycle_status', 'active')
    evidence['course_id'] = course_id
    evidence['data_provenance'] = 'real'
    evidence['source_type'] = 'effective_grade' if effective_grade else 'observation'
    evidence['judgment_source'] = 'teacher' if effective_grade else 'self_report'
    evidence['knowledge_point_ids'] = list(knowledge_point_ids)
    evidence['is_executable_code'] = evidence['evidence_kind'] == 'code_submission'

    sub_meta = evidence.get('submission', {})
    event_type = EVENT_TEACHER_GRADED if effective_grade else EVENT_SUBMISSION_RECEIVED
    source_event_key = f"receipt:{student_id}:{sub_meta.get('submission_id', evidence['record_id'])}"

    learning_event = create_learning_event(
        event_type=event_type,
        student_id=student_id,
        course_id=course_id,
        payload={
            'submission_id': sub_meta.get('submission_id'),
            'record_id': evidence['record_id'],
            'problem_id': evidence.get('problem_id'),
            'knowledge_point_ids': list(knowledge_point_ids),
            'effective_grade': deepcopy(effective_grade) if effective_grade else None,
        },
        provenance={
            'resource_id': evidence.get('problem_id'),
            'version': sub_meta.get('question_version', 1),
            'operator_id': effective_grade['graded_by'] if effective_grade else student_id,
        },
        timestamp=received_at,
    )

    return IngestedEventBundle(
        org_id=org_id,
        course_id=course_id,
        student_id=student_id,
        source_event_key=source_event_key,
        provenance='real',
        source_type=evidence['source_type'],
        judgment_source=evidence['judgment_source'],
        trigger_type='grade_effective' if effective_grade else 'rebuild',
        learning_event=learning_event,
        evidence_packet=evidence,
        knowledge_point_ids=tuple(knowledge_point_ids),
        invalidated_record_ids=(),
        trigger_grade_id=None,
        requires_invalidation=False,
        is_executable_code=evidence['is_executable_code'],
    )
