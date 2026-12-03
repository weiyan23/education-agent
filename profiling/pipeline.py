"""事件驱动学生画像闭环管线。

连接“真实事件摄入（ingestion）→ 证据/版本持久化（version_store）→
增量更新/失效重建（incremental / reconstruction）→ 版本指针 CAS 提交”，
确保：
1. 无模型凭证或非代码题型下，产出的确定性版本不伪造概率与 Java 执行；
2. 增量失败（partial）绝不发布半成品或切换当前有效指针；
3. 改分与撤权事件立即使旧版本失效，并仅基于纯净有效证据重建新版本。
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Optional

from .evidence import is_evidence_active
from .incremental import run_update
from .ingestion import (
    IngestedEventBundle,
    ingest_submission_receipt,
    ingest_v2_domain_event,
    to_ea_state,
)
from .reconstruction import rebuild_profile
from .student_profile import PROMPT_VERSION, StudentProfile
from .version_store import ProfileStoreProtocol


def _resolve_catalog(
    catalog: Optional[dict[str, Any]],
    evidences: list[dict[str, Any]],
    fallback_kps: tuple[str, ...] = (),
) -> dict[str, Any]:
    """解析知识点目录并补充兼容推荐上下文校验的默认元数据；若证据包含未登记知识点则自动补全。"""
    resolved = deepcopy(catalog) if catalog else {}
    resolved.setdefault('version', 'runtime-catalog-v1')
    if not isinstance(resolved.get('prerequisites'), list):
        resolved['prerequisites'] = []
    if not isinstance(resolved.get('associations'), list):
        resolved['associations'] = []
    concepts = resolved.setdefault('concepts', {})
    for ev in evidences:
        for kp in ev.get('knowledge_point_ids', []):
            concepts.setdefault(str(kp), str(kp))
    for kp in fallback_kps:
        concepts.setdefault(str(kp), str(kp))
    return resolved


def _derive_states_from_profile(
    profile_dict: dict[str, Any],
    evidences: list[dict[str, Any]],
    method_kind: str,
) -> dict[str, dict[str, Any]]:
    """从研究画像汇总或确定性有效证据中生成符合 ea 约束的 states 字典。"""
    states: dict[str, dict[str, Any]] = {}
    if method_kind == 'research_prototype':
        summaries = profile_dict.get('summaries', {})
        rec_to_ev_id = {e.get('record_id'): e.get('evidence_id') or e.get('record_id') for e in evidences}
        for cid, summary in summaries.items():
            counts = summary.get('counts', {})
            if counts.get('Bad', 0) > 0:
                raw_state = 'Bad'
            elif counts.get('Good', 0) > 0:
                raw_state = 'Good'
            else:
                raw_state = 'Unknown'
            ev_ids = [rec_to_ev_id.get(rid, rid) for rid in summary.get('evidence_ids', [])]
            states[cid] = {
                'state': to_ea_state(raw_state),
                'evidence_ids': ev_ids,
                'reason': summary.get('evaluation', ''),
            }
        # 对存在证据但尚未产出模型观察的知识点保持客观 unknown
        for ev in evidences:
            ev_id = ev.get('evidence_id') or ev.get('record_id')
            for kp in ev.get('knowledge_point_ids', []):
                if kp not in states:
                    states[kp] = {
                        'state': 'unknown',
                        'evidence_ids': [ev_id],
                        'reason': '该知识点仅记录非代码或待评估有效证据，保持未知状态',
                    }
        return states

    # 确定性统计投影：绝不把统计次数伪装为掌握状态或概率
    for ev in evidences:
        ev_id = ev.get('evidence_id') or ev.get('record_id')
        for kp in ev.get('knowledge_point_ids', []):
            bucket = states.setdefault(
                kp,
                {
                    'state': 'unknown',
                    'evidence_ids': [],
                    'reason': '当前仅基于有效成绩或提交做确定性证据投影，尚未运行研究模型推断',
                },
            )
            bucket['evidence_ids'].append(ev_id)
    return states


def _build_research_fields(method_kind: str, method_version: str, model_id: Optional[str]) -> dict[str, Any]:
    if method_kind == 'rule_statistics':
        return {}
    return {
        'profiling_mode': {
            'status': 'observed',
            'source': model_id or 'research_client',
            'method_version': method_version,
        }
    }


class ProfileEventPipeline:
    """事件驱动画像持久化编排器。"""

    def __init__(
        self,
        store: ProfileStoreProtocol,
        *,
        client: Any = None,
        catalog: Optional[dict[str, Any]] = None,
    ):
        self.store = store
        self.client = client
        self.catalog = deepcopy(catalog)

    def _compute_profile_payload(
        self,
        *,
        student_id: str,
        course_id: str,
        active_evidences: list[dict[str, Any]],
        catalog: dict[str, Any],
        trigger_bundle: Optional[IngestedEventBundle],
        previous_active_snapshot: Optional[dict[str, Any]],
        is_rebuild: bool,
        reason: str,
        operator_id: str,
    ) -> tuple[Optional[dict[str, Any]], str, str, str, dict[str, Any], dict[str, Any], Optional[str]]:
        """统一计算画像快照与状态；返回 (snapshot, method_kind, cap_status, method_ver, states, research_fields, failure_status)。"""
        code_evidences = [
            ev for ev in active_evidences
            if ev.get('evidence_kind', 'code_submission') == 'code_submission' and ev.get('is_executable_code', True)
        ]

        if self.client is not None and code_evidences:
            # 仅对合法代码提交执行模型分析，不把客观选择或教师文本打分伪造成 Java 程序
            if (not is_rebuild) and previous_active_snapshot is not None and trigger_bundle and trigger_bundle.evidence_packet:
                new_pkt = trigger_bundle.evidence_packet
                old_rec_ids = {e.get('record_id') for e in previous_active_snapshot.get('evidence', [])}
                if (
                    trigger_bundle.is_executable_code
                    and new_pkt.get('record_id') not in old_rec_ids
                    and previous_active_snapshot.get('observations') is not None
                    and previous_active_snapshot.get('evidence')
                ):
                    try:
                        # 用临时隔离目录或内存替代？run_update 需要 RunStore；使用 rebuild 或临时 RunStore
                        import tempfile
                        from .run_store import RunStore, fingerprint
                        with tempfile.TemporaryDirectory() as tmpdir:
                            identity = {
                                'student_id': student_id,
                                'base_sha256': fingerprint(previous_active_snapshot),
                                'new_record': new_pkt['record_id'],
                            }
                            with RunStore(Path(tmpdir) / 'run', identity, 12) as run_store:
                                report = run_update(run_store, self.client, previous_active_snapshot, [new_pkt], catalog)
                    except Exception:
                        return None, 'research_prototype', 'connected', PROMPT_VERSION, {}, {}, 'partial_kept_previous'
                    if report.get('status') != 'completed' or not report.get('profile'):
                        return None, 'research_prototype', 'connected', PROMPT_VERSION, {}, {}, 'partial_kept_previous'
                    snapshot = deepcopy(report['profile'])
                    snapshot['course_id'] = course_id
                    states = _derive_states_from_profile(snapshot, active_evidences, 'research_prototype')
                    return (
                        snapshot,
                        'research_prototype',
                        'connected',
                        PROMPT_VERSION,
                        states,
                        _build_research_fields('research_prototype', PROMPT_VERSION, snapshot.get('model_id')),
                        None,
                    )

            # 全量构建或重建纯净有效代码证据集合
            try:
                if is_rebuild:
                    report = rebuild_profile(
                        student_id=student_id,
                        course_id=course_id,
                        valid_evidences_only=code_evidences,
                        catalog=catalog,
                        client=self.client,
                        store=None,
                        reason=reason,
                        operator_id=operator_id,
                    )
                    if report.get('status') != 'completed' or not report.get('profile'):
                        return None, 'research_prototype', 'connected', PROMPT_VERSION, {}, {}, 'rebuild_failed'
                    snapshot = deepcopy(report['profile'])
                else:
                    builder = StudentProfile(student_id, catalog['concepts'], self.client.complete, model_id=self.client.model)
                    snapshot = builder.build(code_evidences)
                    snapshot['course_id'] = course_id
                    snapshot['is_active'] = True
                    snapshot['status'] = 'completed'
                    snapshot['failed_steps'] = []
                    snapshot['stage_models'] = {
                        'extract': builder.model_for('extract'),
                        'summarize': builder.model_for('summarize'),
                    }
            except Exception:
                return (
                    None,
                    'research_prototype',
                    'connected',
                    PROMPT_VERSION,
                    {},
                    {},
                    'rebuild_failed' if is_rebuild else 'partial_kept_previous',
                )

            # 将非代码有效证据合并留在证据清单中（不进 observations）
            code_ids = {e.get('record_id') for e in snapshot.get('evidence', [])}
            for ev in active_evidences:
                if ev.get('record_id') not in code_ids:
                    snapshot.setdefault('evidence', []).append(deepcopy(ev))
            states = _derive_states_from_profile(snapshot, active_evidences, 'research_prototype')
            return (
                snapshot,
                'research_prototype',
                'connected',
                PROMPT_VERSION,
                states,
                _build_research_fields('research_prototype', PROMPT_VERSION, snapshot.get('model_id')),
                None,
            )

        # 无模型凭证或纯非代码客观题/教师评分场景：输出严格诚实的确定性投影快照
        snapshot = {
            'student_id': student_id,
            'course_id': course_id,
            'model_id': None,
            'prompt_version': 'effective-grade-statistics-v1',
            'concepts': deepcopy(catalog['concepts']),
            'observations': [],
            'summaries': {},
            'evidence': deepcopy(active_evidences),
            'is_active': True,
            'status': 'completed',
        }
        states = _derive_states_from_profile(snapshot, active_evidences, 'rule_statistics')
        return snapshot, 'rule_statistics', 'not_connected', 'effective-grade-statistics-v1', states, {}, None

    def apply_bundle(
        self,
        bundle: IngestedEventBundle,
        *,
        catalog: Optional[dict[str, Any]] = None,
        expected_version: Optional[int] = None,
        defer_rebuild: bool = False,
    ) -> dict[str, Any]:
        """执行标准化事件包的持久化入库、失效或版本构建闭环。"""
        # 1. 事件与证据入库（自带幂等去重与旧证据替代/撤销）
        record_res = self.store.record_event(bundle)
        latest_before = self.store.get_latest_version(bundle.org_id, bundle.course_id, bundle.student_id)

        if record_res['status'] == 'idempotent_replay':
            # 若同一事件此前已生成版本则直接幂等返回
            versions = self.store.list_versions(bundle.org_id, bundle.course_id, bundle.student_id)
            for ver in reversed(versions):
                if ver['trigger_event_key'] == bundle.source_event_key:
                    return {
                        'status': 'idempotent_replay',
                        'event_id': record_res['event_id'],
                        'evidence_id': record_res['evidence_id'],
                        'version_record': ver,
                    }

        evt_type = bundle.learning_event['event_type']
        # 纯审核流程与授权授予事件仅留痕，不改动当前画像版本
        if (not bundle.requires_invalidation) and bundle.evidence_packet is None:
            return {
                'status': 'event_recorded_only',
                'event_id': record_res['event_id'],
                'event_type': evt_type,
                'version_record': latest_before,
            }

        active_evidences = self.store.get_active_evidences(
            bundle.org_id,
            bundle.course_id,
            bundle.student_id,
            provenance_filter='real' if bundle.provenance == 'real' else None,
        )
        resolved_catalog = _resolve_catalog(catalog or self.catalog, active_evidences, bundle.knowledge_point_ids)
        operator_id = str(bundle.learning_event['provenance'].get('operator_id', 'system'))
        reason = str(bundle.learning_event['payload'].get('reason', evt_type))

        # 2. 改分或撤权分支：必须先使旧画像显式失效
        if bundle.requires_invalidation:
            invalidated_ver = self.store.invalidate_current_version(
                org_id=bundle.org_id,
                course_id=bundle.course_id,
                student_id=bundle.student_id,
                reason=reason,
                operator_id=operator_id,
                trigger_event_key=bundle.source_event_key,
            )
            if defer_rebuild:
                return {
                    'status': 'invalidated_awaiting_rebuild',
                    'event_id': record_res['event_id'],
                    'invalidated_version': invalidated_ver,
                    'active_evidence_count': len(active_evidences),
                }

            cas_expected = expected_version if expected_version is not None else (
                invalidated_ver['version'] if invalidated_ver else (latest_before['version'] if latest_before else 0)
            )
            snapshot, method_kind, cap_status, method_ver, states, r_fields, fail_status = self._compute_profile_payload(
                student_id=bundle.student_id,
                course_id=bundle.course_id,
                active_evidences=active_evidences,
                catalog=resolved_catalog,
                trigger_bundle=bundle,
                previous_active_snapshot=None,
                is_rebuild=True,
                reason=reason,
                operator_id=operator_id,
            )
            if fail_status is not None or snapshot is None:
                return {
                    'status': fail_status or 'rebuild_failed',
                    'event_id': record_res['event_id'],
                    'invalidated_version': invalidated_ver,
                    'version_record': None,
                }

            new_ver = self.store.commit_profile_version(
                org_id=bundle.org_id,
                course_id=bundle.course_id,
                student_id=bundle.student_id,
                trigger_type=bundle.trigger_type,
                trigger_event_key=bundle.source_event_key,
                method_kind=method_kind,
                capability_status=cap_status,
                method_version=method_ver,
                provenance=bundle.provenance,
                profile_snapshot=snapshot,
                states=states,
                research_fields=r_fields,
                evidence_ids=[ev['evidence_id'] for ev in active_evidences],
                trigger_grade_id=bundle.trigger_grade_id,
                expected_version=cas_expected,
            )
            return {
                'status': 'reconstructed',
                'event_id': record_res['event_id'],
                'invalidated_version': invalidated_ver,
                'version_record': new_ver,
            }

        # 3. 常规有效证据增量提交分支
        cas_expected = expected_version if expected_version is not None else (latest_before['version'] if latest_before else 0)
        prev_active_snap = (
            latest_before['profile_snapshot']
            if latest_before is not None and latest_before.get('status') == 'active'
            else None
        )
        snapshot, method_kind, cap_status, method_ver, states, r_fields, fail_status = self._compute_profile_payload(
            student_id=bundle.student_id,
            course_id=bundle.course_id,
            active_evidences=active_evidences,
            catalog=resolved_catalog,
            trigger_bundle=bundle,
            previous_active_snapshot=prev_active_snap,
            is_rebuild=False,
            reason=reason,
            operator_id=operator_id,
        )
        if fail_status is not None or snapshot is None:
            return {
                'status': fail_status or 'partial_kept_previous',
                'event_id': record_res['event_id'],
                'version_record': latest_before,
            }

        new_ver = self.store.commit_profile_version(
            org_id=bundle.org_id,
            course_id=bundle.course_id,
            student_id=bundle.student_id,
            trigger_type=bundle.trigger_type,
            trigger_event_key=bundle.source_event_key,
            method_kind=method_kind,
            capability_status=cap_status,
            method_version=method_ver,
            provenance=bundle.provenance,
            profile_snapshot=snapshot,
            states=states,
            research_fields=r_fields,
            evidence_ids=[ev['evidence_id'] for ev in active_evidences],
            trigger_grade_id=bundle.trigger_grade_id,
            expected_version=cas_expected,
        )
        return {
            'status': 'updated',
            'event_id': record_res['event_id'],
            'evidence_id': record_res['evidence_id'],
            'version_record': new_ver,
        }

    def ingest_and_apply(
        self,
        raw_event: dict[str, Any],
        *,
        catalog: Optional[dict[str, Any]] = None,
        expected_version: Optional[int] = None,
        defer_rebuild: bool = False,
        allow_simulated: bool = False,
    ) -> dict[str, Any]:
        """摄入原始领域事件并自动完成版本持久化流转。"""
        bundle = ingest_v2_domain_event(raw_event, allow_simulated=allow_simulated)
        return self.apply_bundle(
            bundle,
            catalog=catalog,
            expected_version=expected_version,
            defer_rebuild=defer_rebuild,
        )

    def ingest_receipt_and_apply(
        self,
        receipt_or_path: dict[str, Any] | str | Path,
        *,
        course_id: str = 'java_basics',
        org_id: str = 'default',
        effective_grade: Optional[dict[str, Any]] = None,
        knowledge_point_ids: tuple[str, ...] = (),
        catalog: Optional[dict[str, Any]] = None,
        expected_version: Optional[int] = None,
    ) -> dict[str, Any]:
        """摄入本地 submission-receipt-v1 回执并推进画像持久化版本。"""
        bundle = ingest_submission_receipt(
            receipt_or_path,
            course_id=course_id,
            org_id=org_id,
            effective_grade=effective_grade,
            knowledge_point_ids=knowledge_point_ids,
        )
        return self.apply_bundle(bundle, catalog=catalog, expected_version=expected_version)

    def rebuild_from_store(
        self,
        *,
        org_id: str,
        course_id: str,
        student_id: str,
        reason: str = 'explicit_rebuild',
        operator_id: str = 'system',
        trigger_event_key: Optional[str] = None,
        catalog: Optional[dict[str, Any]] = None,
        provenance: str = 'real',
    ) -> dict[str, Any]:
        """从持久化仓库读取全部有效证据并显式重建为新的激活画像版本。"""
        latest = self.store.get_latest_version(org_id, course_id, student_id)
        if latest is not None and latest['status'] == 'active':
            self.store.invalidate_current_version(
                org_id=org_id,
                course_id=course_id,
                student_id=student_id,
                reason=reason,
                operator_id=operator_id,
                trigger_event_key=trigger_event_key,
            )
            latest = self.store.get_latest_version(org_id, course_id, student_id)

        active_evidences = self.store.get_active_evidences(
            org_id,
            course_id,
            student_id,
            provenance_filter='real' if provenance == 'real' else None,
        )
        resolved_catalog = _resolve_catalog(catalog or self.catalog, active_evidences)
        snapshot, method_kind, cap_status, method_ver, states, r_fields, fail_status = self._compute_profile_payload(
            student_id=student_id,
            course_id=course_id,
            active_evidences=active_evidences,
            catalog=resolved_catalog,
            trigger_bundle=None,
            previous_active_snapshot=None,
            is_rebuild=True,
            reason=reason,
            operator_id=operator_id,
        )
        if fail_status is not None or snapshot is None:
            return {'status': fail_status or 'rebuild_failed', 'version_record': None}

        from .run_store import fingerprint
        tkey = trigger_event_key or f'rebuild:{course_id}:{student_id}:{fingerprint([reason, [e["evidence_id"] for e in active_evidences]])[:16]}'
        new_ver = self.store.commit_profile_version(
            org_id=org_id,
            course_id=course_id,
            student_id=student_id,
            trigger_type='rebuild',
            trigger_event_key=tkey,
            method_kind=method_kind,
            capability_status=cap_status,
            method_version=method_ver,
            provenance=provenance,
            profile_snapshot=snapshot,
            states=states,
            research_fields=r_fields,
            evidence_ids=[ev['evidence_id'] for ev in active_evidences],
            expected_version=latest['version'] if latest else 0,
        )
        return {'status': 'reconstructed', 'version_record': new_ver}
