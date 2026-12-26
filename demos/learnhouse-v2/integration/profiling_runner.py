"""V2 在线研究画像运行器与投影适配模块。

负责将 V2 业务层中一类已支持的 Java 代码作答（code_text）及生效评分接入研究内容二画像引擎：
1. 第一轮 Java 作答生效评分 -> 构建研究画像 v1（按知识点写入证据、观察、汇总）；
2. 第二轮 Java 作答生效评分 -> 基于 v1 增量更新生成研究画像 v2（保留旧观察并追加新观察）；
3. 重复事件 -> 严格幂等复用既有结果，不重复调用模型或破坏版本链；
4. 教师改分（grade_corrected） -> 失效旧推断并基于当前窗口内的生效记录重建画像；
5. 下游定位输出 -> 明确给出“在哪一题暴露了什么问题”并绑定 evidence_id 供回查原文与评分。
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Mapping, Optional

from research_adapter import (
    AdapterError,
    CurrentContext,
    JobContext,
    PaidAuthorization,
    Principal,
    ResearchAdapter,
    Snapshot,
)

REPOSITORY = Path(__file__).resolve().parents[3]


class ProfilingRunnerError(ValueError):
    """在线研究画像运行与接入校验异常。"""


@dataclass(frozen=True)
class SupportedJavaEvidence:
    """经过筛选的一类已支持 Java 代码作答及生效评分证据载体。"""

    evidence_id: str
    submission_id: str
    grade_revision_id: str
    binding_id: Optional[str]
    problem_title: str
    question_prompt: str
    program: str
    score: float
    maximum_score: float
    observed_at: str
    concept_codes: tuple[str, ...]
    concept_uuids: tuple[str, ...]
    provenance: str
    grade_revision: int
    items: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class OnlineProfilingProjection:
    """符合 V2 `ea.profile_version` 约束的在线研究画像投影产物。"""

    profile: dict[str, Any]
    states: dict[str, dict[str, Any]]
    research_fields: dict[str, dict[str, Any]]
    exposed_issues: tuple[dict[str, Any], ...]
    observations: tuple[dict[str, Any], ...]
    summaries: dict[str, dict[str, Any]]
    method_kind: str
    capability_status: str
    method_version: str
    provenance: str
    model_connection: str
    profile_dimensions: dict[str, Any] = field(default_factory=dict)


def _profiling_core():
    """惰性引入根目录研究二模块，防止导入阶段触发无关副作用。"""
    if str(REPOSITORY) not in sys.path:
        sys.path.append(str(REPOSITORY))
    from profiling.evidence import validate_learning_evidence
    from profiling.incremental import run_update
    from profiling.reconstruction import rebuild_profile
    from profiling.run_store import RunStore, atomic_json, fingerprint
    from profiling.student_profile import PROMPT_VERSION, StudentProfile
    from recommendation.context import prepare_context
    return (
        StudentProfile,
        PROMPT_VERSION,
        run_update,
        rebuild_profile,
        validate_learning_evidence,
        RunStore,
        atomic_json,
        fingerprint,
        prepare_context,
    )


def _load_java_catalog(target_codes: Optional[set[str]] = None) -> dict[str, Any]:
    """加载规范的 Java 知识点目录并构造符合推荐上下文验证要求的结构。"""
    catalog = json.loads((REPOSITORY / "config" / "java-basics.json").read_text(encoding="utf-8"))
    # This point is part of the V2 Java syllabus but absent from the pilot catalog.
    catalog["concepts"].setdefault("java.boolean", "布尔表达式：关系运算、逻辑组合和短路求值。")
    if target_codes:
        filtered = {code: catalog["concepts"][code] for code in catalog["concepts"] if code in target_codes}
        catalog["concepts"] = filtered
    catalog["prerequisites"] = []
    catalog["associations"] = []
    catalog["relation_sources"] = {}
    return catalog


def build_supported_java_evidence(
    *,
    evidence_id: str,
    submission_row: Mapping[str, Any],
    resource_version_row: Mapping[str, Any],
    grade_revision_row: Mapping[str, Any],
    evaluation_row: Mapping[str, Any],
    kp_uuid_to_code: Mapping[str, str],
    problem_title: str = "",
    binding_id: Optional[str] = None,
) -> Optional[SupportedJavaEvidence]:
    """判定提交是否属于可接入在线研究画像的一类 Java 代码作答，并提取标准化载体。

    若题目不含 `code_text` 作答，或没有任何已支持的知识点映射，则返回 None（交由规则统计兜底）。
    """
    content = resource_version_row.get("content") or {}
    questions = content.get("questions") or []
    answers = {
        a.get("item_id"): a.get("value")
        for a in (submission_row.get("answer_snapshot") or {}).get("answers", [])
        if isinstance(a, dict)
    }

    code_items = [q for q in questions if isinstance(q, dict) and q.get("type") == "code_text"]
    if not code_items:
        return None

    catalog = _load_java_catalog()
    valid_codes = set(catalog["concepts"].keys())

    chosen_prompts: list[str] = []
    chosen_programs: list[str] = []
    matched_codes: list[str] = []
    matched_uuids: list[str] = []

    details = evaluation_row.get("details") or {}
    scores = {x["item_id"]: x["score"] for x in details.get("item_scores", [])
              if isinstance(x, dict) and "score" in x and "item_id" in x}
    items = []
    for q in code_items:
        if str(q.get("language") or "java").lower() != "java":
            continue
        item_id = q.get("item_id")
        val = answers.get(item_id)
        if not isinstance(val, str) or not val.strip():
            continue
        q_kps = [str(k) for k in (q.get("knowledge_point_ids") or content.get("knowledge_point_ids") or [])]
        codes = list(dict.fromkeys(kp_uuid_to_code[k] for k in q_kps if kp_uuid_to_code.get(k) in valid_codes))
        if not codes:
            continue
        score = scores.get(item_id, evaluation_row["score"] if len(questions) == 1 else None)
        maximum = q.get("maximum_score", evaluation_row["maximum_score"])
        items.append(dict(item_id=item_id, codes=codes, prompt=q.get("prompt", ""), program=val,
                          score=float(score) if score is not None else None, maximum=float(maximum)))
        for k_uuid in q_kps:
            code = kp_uuid_to_code.get(k_uuid)
            if code and code in valid_codes:
                if code not in matched_codes:
                    matched_codes.append(code)
                    matched_uuids.append(k_uuid)
        mark = "未分项评分" if score is None else f"{score}/{maximum}"
        chosen_prompts.append(f"[{item_id}，{mark}] {q.get('prompt', '')}")
        chosen_programs.append(val)

    if not chosen_programs or not matched_codes:
        return None

    # Regrading an old submission must not make it the most recent learning event.
    observed_at = (submission_row.get("accepted_at") or grade_revision_row.get("effective_at")
                   or grade_revision_row.get("created_at"))
    if isinstance(observed_at, datetime):
        ts = observed_at.astimezone(timezone.utc).isoformat()
    else:
        ts = str(observed_at or datetime.now(timezone.utc).isoformat())

    title = problem_title or str(content.get("title") or "Java 编程练习")
    return SupportedJavaEvidence(
        evidence_id=str(evidence_id),
        submission_id=str(submission_row["id"]),
        grade_revision_id=str(grade_revision_row["id"]),
        binding_id=str(binding_id) if binding_id else None,
        problem_title=title,
        question_prompt="\n\n".join(chosen_prompts),
        program="\n\n".join(chosen_programs),
        score=float(evaluation_row["score"]),
        maximum_score=float(evaluation_row["maximum_score"]),
        observed_at=ts,
        concept_codes=tuple(matched_codes),
        concept_uuids=tuple(matched_uuids),
        provenance=str(submission_row.get("provenance") or "demo"),
        grade_revision=int(grade_revision_row.get("revision") or 1),
        items=tuple(items),
    )


def _to_research_record(ev: SupportedJavaEvidence, worker_student_id: str, *, for_fixture: bool) -> dict[str, Any]:
    """将 V2 支持证据转换为研究画像引擎可消费的标准记录，并保留定位索引。"""
    _, _, _, _, _, _, _, fingerprint, _ = _profiling_core()
    question_text = f"【{ev.problem_title}】\n{ev.question_prompt}"
    record_id = "submission:" + fingerprint([worker_student_id, ev.submission_id])
    row: dict[str, Any] = {
        "record_id": record_id,
        "student_id": worker_student_id,
        "problem_id": ev.submission_id,
        "question": question_text,
        "program": ev.program,
        "source": {"file": record_id, "index": 0, "sha256": fingerprint(ev.program)},
        "evidence_kind": "code_submission",
        "effective_grade": {
            "score": ev.score,
            "max_score": ev.maximum_score,
            "status": "effective",
            "graded_by": "v2_teacher_or_rule",
            "graded_at": ev.observed_at,
        },
    }
    if for_fixture:
        row["split"] = "test_fixture"
        row["evidence_origin"] = "test_fixture"
    else:
        row["split"] = "live"
        row["evidence_origin"] = "student_submission"
        row["submission"] = {
            "submission_id": ev.submission_id,
            "question_id": ev.submission_id,
            "question_sha256": fingerprint(question_text),
            "generation_run_id": ev.binding_id or "v2_online_grading",
            "received_at": ev.observed_at,
            "submitted_at": ev.observed_at,
            "program_sha256": fingerprint(ev.program),
            "question_text_sha256": fingerprint(question_text),
            "question_version": 1,
        }
    return row


def _fixture_boundary(code, items):
    """仅在单知识点作答中核对同一临界值，不根据扣分推断错误。"""
    if code != "java.condition":
        return None
    for x in items:
        if x["score"] is None or x["score"] == x["maximum"] or len(x["codes"]) != 1:
            continue
        limits = re.findall(r"(?:至少(?:为)?|不低于|达到|大于等于|>=)\s*(-?\d+)(?![.\d])", x["prompt"])
        for limit in limits:
            match = re.search(r"(?<![=>])(?P<op>>|<=)\s*" + re.escape(limit) + r"(?=\s*[)&|;?:])", x["program"])
            if match:
                return (f"{x['item_id']} 对 {limit} 使用了比较 `{match['op']}`，"
                        "请核对恰好等于临界值时进入的分支。")
    return None


class _FixtureProfilingClient:
    """可控离线联调诊断客户端（零外部网络/付费调用）。

    只报告有分题依据的表现，未运行程序，不能由总分推断错误原因或掌握程度。
    """

    def __init__(self, evidence_meta_by_record_id: Mapping[str, SupportedJavaEvidence]):
        self.model = "fixture-java-profiling-v2"
        self.meta_by_record_id = evidence_meta_by_record_id

    def _diagnose_single(self, prompt: str) -> dict[str, Any]:
        ev = next((row for row in self.meta_by_record_id.values()
                   if f"【{row.problem_title}】\n{row.question_prompt}\n\nStudent Program:\n{row.program}" in prompt), None)
        if ev is None:
            raise ProfilingRunnerError("UNBOUND_FIXTURE_RECORD")
        observations = []
        for code in ev.concept_codes:
            items = [item for item in ev.items if code in item["codes"]]
            marks = [f"{x['item_id']} 得分 {x['score']:g}/{x['maximum']:g}" for x in items if x["score"] is not None]
            status = "Unknown"
            desc = "缺少足以定位原因的分题依据。"
            if items and all(x["score"] == x["maximum"] for x in items):
                status, desc = "Good", "关联题目本次得分完整。"
            else:
                issue = _fixture_boundary(code, items)
                if issue:
                    status, desc = "Bad", issue
            observations.append({"concept_id": code, "status": status,
                                 "description": f"《{ev.problem_title}》{'、'.join(marks)}。{desc}"})
        return {"observations": observations}

    def _summarize_concept(self, prompt: str) -> dict[str, Any]:
        counts_match = re.search(r"Counts \(not accuracy\):\s*(\{.*?\})", prompt)
        counts = json.loads(counts_match.group(1)) if counts_match else {}
        good_n = counts.get("Good", 0)
        bad_n = counts.get("Bad", 0)
        unk_n = counts.get("Unknown", 0)
        text = f"本轮汇总包含 {good_n} 次正向表现、{bad_n} 次可复核问题、{unk_n} 次待确认记录。"
        return {"evaluation": text}

    def complete(self, stage: str, prompt: str) -> dict[str, Any]:
        if stage == "extract":
            return self._diagnose_single(prompt)
        if stage == "summarize":
            return self._summarize_concept(prompt)
        raise ValueError(f"Unsupported fixture profiling stage: {stage}")


def _build_projection_from_profile(
    *,
    profile: dict[str, Any],
    evidences: list[SupportedJavaEvidence],
    worker_student_id: str,
    code_to_uuid: Mapping[str, str],
    provenance: str,
    model_connection: str,
    prompt_version: str,
) -> OnlineProfilingProjection:
    """将研究画像字典严格投影为满足 V2 数据库与下游契约的结构。"""
    _, _, _, _, _, _, _, fingerprint, _ = _profiling_core()
    record_to_ev = {
        ("submission:" + fingerprint([worker_student_id, ev.submission_id])): ev
        for ev in evidences
    }

    observations_out: list[dict[str, Any]] = []
    exposed_issues: list[dict[str, Any]] = []
    obs_by_kp: dict[str, list[dict[str, Any]]] = {}

    for o in profile.get("observations", []):
        ev = record_to_ev.get(o.get("evidence_id"))
        if ev is None:
            continue
        code = o["concept_id"]
        kp_uuid = str(code_to_uuid.get(code, code))
        item = {
            "evidence_id": ev.evidence_id,
            "submission_id": ev.submission_id,
            "binding_id": ev.binding_id,
            "grade_revision_id": ev.grade_revision_id,
            "problem_title": ev.problem_title,
            "knowledge_point_id": kp_uuid,
            "concept_code": code,
            "status": o["status"],
            "description": o["description"],
            "kind": o.get("kind", "model_inference"),
            "model_id": o.get("model_id", profile.get("model_id")),
            "prompt_version": prompt_version,
            "effective_grade": {
                "grade_revision_id": ev.grade_revision_id,
                "score": ev.score,
                "max_score": ev.maximum_score,
                "revision": ev.grade_revision,
            },
        }
        observations_out.append(item)
        obs_by_kp.setdefault(code, []).append(item)
        if o["status"] == "Bad":
            exposed_issues.append({
                "evidence_id": ev.evidence_id,
                "submission_id": ev.submission_id,
                "binding_id": ev.binding_id,
                "problem_title": ev.problem_title,
                "knowledge_point_id": kp_uuid,
                "concept_code": code,
                "status": o["status"],
                "issue_description": o["description"],
                # 此版本离线规则只在明确识别临界值比较问题时给出 Bad。
                **({"error_type": "boundary_condition"}
                   if model_connection == "not_verified_fixture" and code == "java.condition"
                   and o.get("model_id", profile.get("model_id")) == "fixture-java-profiling-v2"
                   and _fixture_boundary(code, [q for q in ev.items if code in q["codes"]]) else {}),
                "effective_grade": item["effective_grade"],
                "model_id": item["model_id"],
                "prompt_version": prompt_version,
            })

    states: dict[str, dict[str, Any]] = {}
    summaries_out: dict[str, dict[str, Any]] = {}
    summaries = profile.get("summaries") or {}

    for code, kp_uuid in code_to_uuid.items():
        summary = summaries.get(code)
        ev_ids_for_kp = [ev.evidence_id for ev in evidences if code in ev.concept_codes]
        if not summary:
            if ev_ids_for_kp:
                states[str(kp_uuid)] = {
                    "state": "unknown",
                    "evidence_ids": ev_ids_for_kp,
                    "reason": "该知识点尚无模型提取观察记录，保持未知状态。",
                }
            continue
        counts = dict(summary.get("counts") or {})
        if counts.get("Bad", 0) > 0 and counts.get("Good", 0) > 0:
            ea_state = "conflict"
        elif counts.get("Bad", 0) > 0:
            ea_state = "bad"
        elif counts.get("Good", 0) > 0:
            ea_state = "good"
        else:
            ea_state = "unknown"

        kp_ev_ids = []
        for rid in summary.get("evidence_ids", []):
            ev = record_to_ev.get(rid)
            if ev is not None and ev.evidence_id not in kp_ev_ids:
                kp_ev_ids.append(ev.evidence_id)
        if not kp_ev_ids:
            kp_ev_ids = ev_ids_for_kp

        states[str(kp_uuid)] = {
            "state": ea_state,
            "evidence_ids": kp_ev_ids,
            "reason": summary.get("evaluation", ""),
        }
        summaries_out[code] = {
            "knowledge_point_id": str(kp_uuid),
            "concept_code": code,
            "evaluation": summary.get("evaluation", ""),
            "counts": counts,
            "evidence_ids": kp_ev_ids,
            "model_id": summary.get("model_id", profile.get("model_id")),
            "kind": summary.get("kind", "model_inference"),
        }

    # 严格遵守 PostgreSQL ea.validate_profile() 对 research_fields 每项必须含 status/source/method_version 的硬约束
    research_fields: dict[str, dict[str, Any]] = {
        "concept_summaries": {
            "status": "observed" if summaries_out else "unknown",
            "source": str(profile.get("model_id") or "research_prototype"),
            "method_version": prompt_version,
            "summary": "按知识点归纳研究观察与诊断计数（非概率）",
            "items": summaries_out,
        },
        "exposed_issues": {
            "status": "observed" if exposed_issues else "unknown",
            "source": str(profile.get("model_id") or "research_prototype"),
            "method_version": prompt_version,
            "summary": f"定位到 {len(exposed_issues)} 条待巩固问题观察，每条均绑定可回查证据",
            "items": exposed_issues,
        },
        "observations": {
            "status": "observed" if observations_out else "unknown",
            "source": str(profile.get("model_id") or "research_prototype"),
            "method_version": prompt_version,
            "summary": f"累计 {len(observations_out)} 条逐题研究观察记录",
            "items": observations_out,
        },
        "profile_snapshot_meta": {
            "status": "observed",
            "source": str(profile.get("model_id") or "research_prototype"),
            "method_version": prompt_version,
            "summary": "完整研究画像快照供下一轮增量更新或推荐 C 直接复用",
            "snapshot": profile,
        },
    }

    return OnlineProfilingProjection(
        profile=profile,
        states=states,
        research_fields=research_fields,
        exposed_issues=tuple(exposed_issues),
        observations=tuple(observations_out),
        summaries=summaries_out,
        method_kind="research_prototype",
        capability_status="connected" if model_connection == "response_received" else "unvalidated",
        method_version=prompt_version,
        provenance=provenance,
        model_connection=model_connection,
    )


def _to_live_execution_record(
    row: Mapping[str, Any],
    ev: SupportedJavaEvidence,
    fingerprint,
) -> dict[str, Any]:
    """将 fixture 隔离快照记录转换为核心引擎校验所需的 live 学生作答结构。"""
    live = deepcopy(dict(row))
    live["split"] = "live"
    live["evidence_origin"] = "student_submission"
    live.setdefault(
        "submission",
        {
            "submission_id": ev.submission_id,
            "question_id": ev.submission_id,
            "question_sha256": fingerprint(live["question"]),
            "generation_run_id": ev.binding_id or "v2_fixture",
            "received_at": ev.observed_at,
            "submitted_at": ev.observed_at,
            "program_sha256": fingerprint(live["program"]),
            "question_text_sha256": fingerprint(live["question"]),
            "question_version": 1,
        },
    )
    return live


def _empty_completed_profile(worker_student_id: str, catalog: Mapping[str, Any]) -> dict[str, Any]:
    """构造空但完整的基线画像，使在线真实作答可通过 update 流程安全建版或重建。"""
    return {
        "student_id": worker_student_id,
        "concepts": dict(catalog["concepts"]),
        "status": "completed",
        "failed_steps": [],
        "evidence": [],
        "observations": [],
        "summaries": {},
        "is_active": True,
    }


def _normalize_base_profile_for_update(
    previous_snapshot: Optional[dict[str, Any]],
    catalog: dict[str, Any],
    worker_student_id: str,
    *,
    for_fixture: bool,
) -> Optional[dict[str, Any]]:
    """检查并归一化上一版有效快照，使其兼容增量更新和 fixture/execute 隔离规则。"""
    if not isinstance(previous_snapshot, dict) or previous_snapshot.get("student_id") != worker_student_id:
        return None
    if previous_snapshot.get("status") != "completed" or previous_snapshot.get("failed_steps"):
        return None
    # fixture 模式下允许从上一轮 fixture 快照增量推进，execute 模式下严禁引用 test_fixture
    if not for_fixture:
        if str(previous_snapshot.get("model_id", "")).startswith("fixture-"):
            return None
        for ev in previous_snapshot.get("evidence", []):
            if ev.get("split") == "test_fixture":
                return None
    normalized = deepcopy(previous_snapshot)
    normalized.setdefault("concepts", {})
    normalized["concepts"].update(catalog["concepts"])
    return normalized


def run_fixture_profiling(
    storage: Path,
    active,
    *,
    actor_id: str,
    course_id: str,
    worker_student_id: str,
    job_id: str,
    evidences: list[SupportedJavaEvidence],
    latest_evidence: SupportedJavaEvidence,
    code_to_uuid: Mapping[str, str],
    base_snapshot: Optional[dict[str, Any]] = None,
    force_rebuild: bool = False,
) -> OnlineProfilingProjection:
    """使用离线受控响应运行第一轮建版、第二轮增量或改分重建，返回标准 V2 投影结果。"""
    if not evidences:
        raise ProfilingRunnerError("NO_SUPPORTED_JAVA_EVIDENCE")
    (
        StudentProfile,
        PROMPT_VERSION,
        run_update,
        rebuild_profile,
        _,
        RunStore,
        atomic_json,
        fingerprint,
        _,
    ) = _profiling_core()

    target_codes = set(code_to_uuid.keys())
    catalog = _load_java_catalog(target_codes)
    target_tuple = tuple(sorted(catalog["concepts"].keys()))
    if not target_tuple:
        raise ProfilingRunnerError("UNKNOWN_RESEARCH_CONCEPT")

    meta_by_rec_id = {
        ("submission:" + fingerprint([worker_student_id, ev.submission_id])): ev
        for ev in evidences
    }
    fixture_client = _FixtureProfilingClient(meta_by_rec_id)

    # 改分重建模式：严格脱离旧推断，仅基于纯净有效证据全集重建
    if force_rebuild or base_snapshot is None:
        all_records = [_to_research_record(ev, worker_student_id, for_fixture=True) for ev in evidences]
        snapshot_records = all_records[-5:]
        operation = "profile"
        normalized_base = None
    else:
        normalized_base = _normalize_base_profile_for_update(
            base_snapshot, catalog, worker_student_id, for_fixture=True
        )
        if normalized_base is None:
            all_records = [_to_research_record(ev, worker_student_id, for_fixture=True) for ev in evidences]
            snapshot_records = all_records[-5:]
            operation = "profile"
        else:
            new_record = _to_research_record(latest_evidence, worker_student_id, for_fixture=True)
            snapshot_records = [new_record]
            operation = "update"

    principal = Principal(
        actor_id,
        course_id,
        frozenset({worker_student_id}),
        frozenset(target_tuple),
        frozenset({operation}),
    )
    snapshot = Snapshot(
        student_id=worker_student_id,
        catalog=catalog,
        allowed_concept_ids=target_tuple,
        source_kind="test_fixture",
        profile=normalized_base,
        records=tuple(snapshot_records),
    )
    job = JobContext(job_id, job_id, 0, 1)

    def fixture_transport(argv, *, cwd, timeout):
        output = Path(argv[argv.index("--output") + 1])
        live_records = [
            _to_live_execution_record(
                r,
                meta_by_rec_id.get(r["record_id"], latest_evidence),
                fingerprint,
            )
            for r in snapshot.records
        ]
        if operation == "profile":
            with RunStore(output, {"kind": "fixture-v2-profiling", "job_id": job_id}, 12) as store:
                builder = StudentProfile(worker_student_id, catalog["concepts"], fixture_client.complete, model_id=fixture_client.model)
                built = builder.build(live_records)
                built.update(
                    status="completed",
                    failed_steps=[],
                    stage_models={"extract": fixture_client.model, "summarize": fixture_client.model},
                    is_active=True,
                )
                atomic_json(output / "profile.json", built)
                store.state["status"] = "completed"
                store.export()
        else:
            with RunStore(
                output,
                {"kind": "fixture-v2-profiling-update", "base": fingerprint(normalized_base), "job_id": job_id},
                12,
            ) as store:
                # run_update 内部校验要求将 test_fixture 记录及旧快照统一以 live 结构执行增量合并
                base_live = deepcopy(normalized_base)
                ev_by_sub_id = {ev.submission_id: ev for ev in evidences}
                for idx, old_ev in enumerate(base_live.get("evidence", [])):
                    if old_ev.get("split") == "test_fixture":
                        matched = meta_by_rec_id.get(old_ev.get("record_id", "")) or ev_by_sub_id.get(old_ev.get("problem_id", ""), latest_evidence)
                        base_live["evidence"][idx] = _to_live_execution_record(old_ev, matched, fingerprint)
                run_update(store, fixture_client, base_live, live_records, catalog)
        return subprocess.CompletedProcess(argv, 0)

    try:
        adapter = ResearchAdapter(
            storage,
            lambda *_: CurrentContext(0, 1, active()),
            repository=REPOSITORY,
            interpreter=Path(sys.executable),
            transport=fixture_transport,
            fixture_transport=True,
        )
        result = adapter.run(operation, principal, snapshot, job, mode="fixture", max_calls=12)
        if result.status != "completed" or result.model_connection != "not_verified_fixture":
            raise ProfilingRunnerError(result.error_code or "FIXTURE_PROFILING_UNAVAILABLE")
        if operation == "profile":
            artifact = result.artifact_refs[0]
            profile_dict = adapter.read_profile(principal, snapshot, job, artifact)
        else:
            update_art = next(a for a in result.artifact_refs if a.kind == "update")
            report = adapter.read_update(principal, snapshot, job, update_art)
            profile_dict = report["profile"]

        return _build_projection_from_profile(
            profile=profile_dict,
            evidences=evidences,
            worker_student_id=worker_student_id,
            code_to_uuid=code_to_uuid,
            provenance="simulated",
            model_connection="not_verified_fixture",
            prompt_version=PROMPT_VERSION,
        )
    except AdapterError as exc:
        raise ProfilingRunnerError(exc.code) from exc


def run_real_profiling(
    storage: Path,
    active,
    *,
    actor_id: str,
    course_id: str,
    worker_student_id: str,
    job_id: str,
    evidences: list[SupportedJavaEvidence],
    latest_evidence: SupportedJavaEvidence,
    code_to_uuid: Mapping[str, str],
    env_file: Path,
    max_calls: int = 12,
    base_snapshot: Optional[dict[str, Any]] = None,
    force_rebuild: bool = False,
) -> OnlineProfilingProjection:
    """在服务端已明确配置凭证与额度授权下，调用真实模型 CLI 执行在线画像更新或重建。"""
    if not evidences:
        raise ProfilingRunnerError("NO_SUPPORTED_JAVA_EVIDENCE")
    _, PROMPT_VERSION, _, _, _, _, _, _, _ = _profiling_core()
    catalog = _load_java_catalog(set(code_to_uuid.keys()))
    target_tuple = tuple(sorted(catalog["concepts"].keys()))

    normalized_base = None if force_rebuild else _normalize_base_profile_for_update(
        base_snapshot, catalog, worker_student_id, for_fixture=False
    )
    operation = "update"
    if normalized_base is not None:
        records = (_to_research_record(latest_evidence, worker_student_id, for_fixture=False),)
    else:
        # research_adapter 对 profile 操作仅放行历史 train 数据集，真学生 live 提交统一经空基线走 update 建版/重建
        normalized_base = _empty_completed_profile(worker_student_id, catalog)
        records = tuple(
            _to_research_record(ev, worker_student_id, for_fixture=False)
            for ev in evidences[-5:]
        )

    principal = Principal(
        actor_id,
        course_id,
        frozenset({worker_student_id}),
        frozenset(target_tuple),
        frozenset({operation}),
    )
    snapshot = Snapshot(
        student_id=worker_student_id,
        catalog=catalog,
        allowed_concept_ids=target_tuple,
        source_kind="real_student",
        profile=normalized_base,
        records=records,
    )
    job = JobContext(job_id, job_id, 0, 1)
    fp = ResearchAdapter.input_fingerprint(operation, principal, snapshot, job, max_calls)
    auth = PaidAuthorization(
        job_id,
        actor_id,
        job_id,
        operation,
        fp,
        max_calls,
        datetime.now(timezone.utc) + timedelta(minutes=2),
    )
    try:
        adapter = ResearchAdapter(
            storage,
            lambda *_: CurrentContext(0, 1, active()),
            repository=REPOSITORY,
            interpreter=Path(sys.executable),
            env_file=env_file,
        )
        result = adapter.run(operation, principal, snapshot, job, mode="execute", max_calls=max_calls, authorization=auth)
        if result.status != "completed" or result.model_connection != "response_received":
            raise ProfilingRunnerError(result.error_code or "PROFILING_" + result.status.upper())
        if operation == "profile":
            profile_dict = adapter.read_profile(principal, snapshot, job, result.artifact_refs[0])
        else:
            update_art = next(a for a in result.artifact_refs if a.kind == "update")
            profile_dict = adapter.read_update(principal, snapshot, job, update_art)["profile"]
        return _build_projection_from_profile(
            profile=profile_dict,
            evidences=evidences,
            worker_student_id=worker_student_id,
            code_to_uuid=code_to_uuid,
            provenance="real",
            model_connection="response_received",
            prompt_version=PROMPT_VERSION,
        )
    except AdapterError as exc:
        raise ProfilingRunnerError(exc.code) from exc


def freeze_online_projection(projection, events, code_to_uuid, *, store, course_id, student_id,
                             version_id, previous, provenance, kp_id_to_canonical_id=None):
    """Bind every observation to the effective grade for this submission AND concept."""
    from profiling.adapter import export_profile_for_recommendation
    from profiling_bridge import prepare_research_profile_handoff

    catalog = _load_java_catalog(set(code_to_uuid))
    prof_concepts = projection.profile.get("concepts") if isinstance(projection.profile, Mapping) else {}
    if isinstance(prof_concepts, Mapping):
        for c_code in code_to_uuid:
            if c_code not in catalog["concepts"] and c_code in prof_concepts:
                catalog["concepts"][c_code] = str(prof_concepts[c_code])
    source = deepcopy(projection.profile)
    # Self-reports are private profile context, not evidence of mastery for the recommender.
    if isinstance(source.get("profile_dimensions"), dict):
        source["profile_dimensions"].pop("affect_and_motivation", None)
    source.update(course_id=str(course_id), method_kind="research_prototype")
    exported = export_profile_for_recommendation(source, str(student_id), str(course_id))
    if not exported.get("is_eligible_for_recommendation") or not exported.get("observations"):
        raise ProfilingRunnerError("INCOMPLETE_OBSERVATIONS")
    kp_map = kp_id_to_canonical_id or {}
    by_point = {}
    for e in events:
        raw_kp = str(e["knowledge_point_id"])
        canon_kp = str(kp_map.get(raw_kp, raw_kp))
        by_point.setdefault((str(e["submission_id"]), canon_kp), str(e["id"]))
        by_point.setdefault((str(e["submission_id"]), raw_kp), str(e["id"]))
    submissions = {row["record_id"]: row["problem_id"] for row in exported["evidence"]}
    bindings, states = {}, {}
    for obs in exported["observations"]:
        rid, code = obs["evidence_id"], obs["concept_id"]
        key = (submissions[rid], code_to_uuid[code])
        if key not in by_point:
            raise ProfilingRunnerError("UNBOUND_CONCEPT")
        bindings.setdefault(rid, {})[code] = by_point[key]
    if set(submissions) != set(bindings):
        raise ProfilingRunnerError("UNMAPPED_SUBMISSION")
    fields = deepcopy(projection.research_fields)
    for code, entry in exported["summaries"].items():
        point = projection.states[code_to_uuid[code]]
        ids = entry["evidence_ids"]
        states[code] = dict(state=point["state"], reason=point["reason"], evidence_ids=list(ids))
        fields["concept_summaries"]["items"][code]["evidence_ids"] = [bindings[rid][code] for rid in ids]
    exported["states"] = states
    for field_name in ("observations", "exposed_issues"):
        for item in fields[field_name]["items"]:
            item["evidence_id"] = by_point[(item["submission_id"], item["knowledge_point_id"])]
    version = previous["version"] + 1 if previous else 1
    handoff = prepare_research_profile_handoff(
        exported, catalog, input_store=store, profile_version_id=version_id, version=version,
        previous_profile_version_id=previous["id"] if previous else None, course_id=course_id,
        student_id=student_id, code_to_uuid=code_to_uuid, evidence_id_by_record=bindings,
        method_version=projection.method_version, provenance=provenance,
        requirements=["仅依据有效观察选择待练知识点。无明确问题时不要把未知或总分扣分当作薄弱。"])
    fields.update(handoff["research_fields"])
    fields["profiling_mode"]["mode"] = "fixture" if projection.model_connection == "not_verified_fixture" else "model"
    return handoff, fields


def _mixed_core():
    """惰性加载混合题型分析引擎与受控 API 客户端。"""
    if str(REPOSITORY) not in sys.path:
        sys.path.append(str(REPOSITORY))
    from profiling.api_client import CachedChatClient, read_env, send_chat
    from profiling.mixed_analyzer import (
        MIXED_PROMPT_VERSION,
        SUPPORTED_QUESTION_TYPES,
        BehaviorStats,
        FixtureMixedProfilingClient,
        MixedQuestionItem,
        MixedSubmissionAnalyzer,
        MixedSubmissionEvidence,
        SelfReportRecord,
        aggregate_five_dimensions,
        build_handoff_compatible_profile,
        normalize_difficulty,
        normalize_resource_purpose,
    )
    return (
        CachedChatClient,
        read_env,
        send_chat,
        MIXED_PROMPT_VERSION,
        SUPPORTED_QUESTION_TYPES,
        BehaviorStats,
        FixtureMixedProfilingClient,
        MixedQuestionItem,
        MixedSubmissionAnalyzer,
        MixedSubmissionEvidence,
        SelfReportRecord,
        aggregate_five_dimensions,
        build_handoff_compatible_profile,
        normalize_difficulty,
        normalize_resource_purpose,
    )


def build_mixed_v2_evidence(
    *,
    default_evidence_id: str,
    evidence_ids_by_concept: Mapping[str, str],
    submission_row: Mapping[str, Any],
    resource_version_row: Mapping[str, Any],
    grade_revision_row: Mapping[str, Any],
    evaluation_row: Mapping[str, Any],
    kp_uuid_to_code: Mapping[str, str],
    kp_id_to_canonical_id: Optional[Mapping[str, str]] = None,
    rubric_criteria: Optional[list[Mapping[str, Any]]] = None,
    attempt_row: Optional[Mapping[str, Any]] = None,
    problem_title: str = "",
    binding_id: Optional[str] = None,
):
    """构建支持单选、判断、简答、编程（及扩展多选、填空）的混合题型整卷证据。"""
    (
        _,
        _,
        _,
        _,
        SUPPORTED_QUESTION_TYPES,
        _,
        _,
        MixedQuestionItem,
        _,
        MixedSubmissionEvidence,
        _,
        _,
        _,
        normalize_difficulty,
        normalize_resource_purpose,
    ) = _mixed_core()

    content = resource_version_row.get("content") or {}
    restricted = resource_version_row.get("restricted_content") or {}
    source_manifest = resource_version_row.get("source_manifest") or {}
    questions = content.get("questions") or []
    if not isinstance(questions, list) or not questions:
        return None

    answers_map = {
        str(a.get("item_id")): a.get("value")
        for a in (submission_row.get("answer_snapshot") or {}).get("answers", [])
        if isinstance(a, Mapping) and a.get("item_id") is not None
    }
    ref_map = {
        str(a.get("item_id")): a
        for a in (restricted.get("answers") or [])
        if isinstance(a, Mapping) and a.get("item_id") is not None
    }
    criteria_map: dict[str, str] = {}
    for c in (rubric_criteria or []):
        if isinstance(c, Mapping) and c.get("item_id"):
            criteria_map[str(c["item_id"])] = str(c.get("description") or "")

    eval_details = evaluation_row.get("details") or {}
    if isinstance(eval_details, str):
        try:
            eval_details = json.loads(eval_details)
        except ValueError:
            eval_details = {}
    item_scores_raw = eval_details.get("item_scores") or evaluation_row.get("item_scores") or []
    item_score_map: dict[str, Mapping[str, Any]] = {}
    if isinstance(item_scores_raw, list):
        for s_entry in item_scores_raw:
            if isinstance(s_entry, Mapping) and s_entry.get("item_id") is not None:
                item_score_map[str(s_entry["item_id"])] = s_entry

    eval_fb_raw = evaluation_row.get("feedback")
    overall_fb = ""
    if isinstance(eval_fb_raw, Mapping):
        overall_fb = str(eval_fb_raw.get("text") or eval_fb_raw.get("reason") or "").strip()
    elif isinstance(eval_fb_raw, str):
        overall_fb = eval_fb_raw.strip()

    assessment = content.get("assessment") or source_manifest.get("assessment") or {}
    doc_difficulty = normalize_difficulty(
        assessment.get("difficulty") or content.get("difficulty") or source_manifest.get("difficulty")
    )
    purpose = "exam" if any(normalize_resource_purpose(value) == "exam" for value in (
        assessment.get("kind"), content.get("resource_purpose"), content.get("purpose"),
        content.get("kind"), source_manifest.get("resource_kind"), source_manifest.get("resource_purpose"),
    )) else "practice"

    built_items = []
    for q in questions:
        if not isinstance(q, Mapping):
            continue
        qtype = str(q.get("type") or "").strip()
        if qtype not in SUPPORTED_QUESTION_TYPES:
            continue
        if qtype == "code_text" and str(q.get("language") or "java").lower() != "java":
            continue
        iid = str(q.get("item_id") or "")
        if not iid:
            continue

        raw_kps = [str(k) for k in (q.get("knowledge_point_ids") or content.get("knowledge_point_ids") or [])]
        c_codes: list[str] = []
        c_uuids: list[str] = []
        for k_uuid in raw_kps:
            code = kp_uuid_to_code.get(k_uuid)
            canonical_uuid = str((kp_id_to_canonical_id or {}).get(k_uuid, k_uuid))
            if code and code not in c_codes:
                c_codes.append(code)
                c_uuids.append(canonical_uuid)
        if not c_codes:
            continue

        s_info = item_score_map.get(iid, {})
        iscore = float(s_info["score"]) if s_info.get("score") is not None else None
        feedback = str(s_info.get("teacher_feedback") or s_info.get("feedback") or s_info.get("comment") or "").strip()
        remarks = [feedback] if feedback else []
        for key, label in (("misconception", "概念核对"), ("missing_points", "缺失要点"),
                           ("logic_issue", "逻辑问题"), ("boundary_issue", "边界问题"),
                           ("format_issue", "输出格式问题")):
            value = str(s_info.get(key) or "").strip()
            if value:
                remarks.append(f"{label}：{value}")
        ifb = "；".join(remarks)
        ref_info = ref_map.get(iid, {})
        choices_tuple = tuple(
            {"key": str(ch.get("key", "")), "label": str(ch.get("label", ""))}
            for ch in (q.get("choices") or [])
            if isinstance(ch, Mapping)
        )
        q_diff = normalize_difficulty(q.get("difficulty"))
        if q_diff == "unspecified":
            q_diff = doc_difficulty

        q_max = float(q.get("maximum_score") or evaluation_row.get("maximum_score") or 100.0)
        stu_val = answers_map.get(iid)
        ref_val = ref_info.get("value")
        if iscore is None and len(questions) == 1 and evaluation_row.get("score") is not None:
            iscore = float(evaluation_row["score"])
        elif iscore is None and ref_val is not None and qtype in ("boolean", "single_choice", "multiple_choice"):
            if qtype == "multiple_choice" and isinstance(stu_val, list) and isinstance(ref_val, list):
                matched_ans = sorted(str(x) for x in stu_val) == sorted(str(x) for x in ref_val)
            else:
                matched_ans = stu_val == ref_val
            iscore = q_max if matched_ans else 0.0

        built_items.append(
            MixedQuestionItem(
                item_id=iid,
                question_type=qtype,
                prompt=str(q.get("prompt") or ""),
                maximum_score=q_max,
                concept_codes=tuple(c_codes),
                concept_uuids=tuple(c_uuids),
                difficulty=q_diff,
                language=str(q.get("language")) if q.get("language") else None,
                choices=choices_tuple,
                student_answer=stu_val,
                reference_answer=ref_val,
                reference_rationale=str(ref_info.get("rationale") or ""),
                rubric_description=str(q.get("rubric") or criteria_map.get(iid, "")),
                item_score=iscore,
                teacher_feedback=ifb,
            )
        )

    if not built_items:
        return None

    # Preserve the original attempt sequence when an earlier submission is regraded.
    observed_at = (submission_row.get("accepted_at") or grade_revision_row.get("effective_at")
                   or grade_revision_row.get("created_at"))
    if isinstance(observed_at, datetime):
        ts = observed_at.astimezone(timezone.utc).isoformat()
    else:
        ts = str(observed_at or datetime.now(timezone.utc).isoformat())

    title = problem_title or str(content.get("title") or "混合题型作业")
    attempt_no = int((attempt_row or {}).get("attempt_no") or submission_row.get("attempt_no") or 1)
    draft_rev = int((attempt_row or {}).get("draft_revision") or submission_row.get("draft_revision") or 0)

    return MixedSubmissionEvidence(
        default_evidence_id=str(default_evidence_id),
        evidence_ids_by_concept=dict(evidence_ids_by_concept),
        submission_id=str(submission_row["id"]),
        grade_revision_id=str(grade_revision_row["id"]),
        binding_id=str(binding_id) if binding_id else None,
        problem_title=title,
        resource_purpose=purpose,
        total_score=float(evaluation_row["score"]),
        maximum_score=float(evaluation_row["maximum_score"]),
        overall_feedback=overall_fb,
        grade_reason=str(grade_revision_row.get("reason") or ""),
        judgment_source=str(evaluation_row.get("source") or "teacher"),
        observed_at=ts,
        provenance=str(submission_row.get("provenance") or "demo"),
        grade_revision=int(grade_revision_row.get("revision") or 1),
        attempt_no=attempt_no,
        draft_saves=draft_rev,
        items=tuple(built_items),
    )


def _compose_mixed_research_fields(
    *,
    aggregated: Mapping[str, Any],
    round_cache: Mapping[str, list[dict[str, Any]]],
    model_source: str,
    prompt_version: str,
) -> dict[str, dict[str, Any]]:
    """包装符合 PostgreSQL `ea.validate_profile()`（status/source/method_version 必填）的 research_fields。"""
    summaries_out = aggregated["concept_summaries"]
    exposed_issues = aggregated["exposed_issues"]
    observations_out = aggregated["observations"]
    dims = aggregated["profile_dimensions"]
    aff_status = (dims.get("affect_and_motivation") or {}).get("status", "unknown")

    return {
        "concept_summaries": {
            "status": "observed" if summaries_out else "unknown",
            "source": model_source,
            "method_version": prompt_version,
            "summary": "按知识点归纳混合题型表现、掌握分层与观察计数（非概率）",
            "items": summaries_out,
        },
        "exposed_issues": {
            "status": "observed" if exposed_issues else "unknown",
            "source": model_source,
            "method_version": prompt_version,
            "summary": f"按小题定位到 {len(exposed_issues)} 条具体错误，区分知识理解、粗心失误与格式错误",
            "items": exposed_issues,
        },
        "observations": {
            "status": "observed" if observations_out else "unknown",
            "source": model_source,
            "method_version": prompt_version,
            "summary": f"累计 {len(observations_out)} 条分题多源观察记录",
            "items": observations_out,
        },
        "profile_dimensions": {
            "status": "observed" if summaries_out else "unknown",
            "source": model_source,
            "method_version": prompt_version,
            "summary": f"五维动态学生画像（情绪与动机状态：{aff_status}）",
            "items": dims,
        },
        "mixed_round_cache": {
            "status": "observed",
            "source": model_source,
            "method_version": prompt_version,
            "summary": "按生效评分版本缓存分题诊断结果，用于增量轮次复用与改分精准重算",
            "items": dict(round_cache),
        },
    }


def run_mixed_online_profiling(
    storage: Path,
    *,
    student_id: str,
    course_id: str,
    submissions: list[Any],
    code_to_uuid: Mapping[str, str],
    concept_labels: Mapping[str, str],
    behavior: Optional[Any] = None,
    self_reports: Optional[list[Any]] = None,
    env_file: Optional[Path] = None,
    previous_research_fields: Optional[Mapping[str, Any]] = None,
    force_rebuild: bool = False,
    provenance: str = "demo",
    transport: Optional[Any] = None,
) -> OnlineProfilingProjection:
    """运行混合题型五维动态画像构建（支持真实 DeepSeek API 与离线 Fixture 两种模式）。"""
    if not submissions:
        raise ProfilingRunnerError("NO_MIXED_SUBMISSION_EVIDENCE")
    (
        CachedChatClient,
        read_env,
        send_chat,
        MIXED_PROMPT_VERSION,
        _,
        BehaviorStats,
        FixtureMixedProfilingClient,
        _,
        MixedSubmissionAnalyzer,
        _,
        _,
        aggregate_five_dimensions,
        build_handoff_compatible_profile,
        _,
        _,
    ) = _mixed_core()

    storage.mkdir(mode=0o700, parents=True, exist_ok=True)
    base_cat = _load_java_catalog()
    concepts_dict = {
        code: base_cat["concepts"].get(code) or concept_labels.get(code, code)
        for code in code_to_uuid
    }
    if not concepts_dict:
        raise ProfilingRunnerError("UNKNOWN_RESEARCH_CONCEPT")

    if env_file is not None:
        if transport is None and (os.environ.get("EA_PROFILING_ENABLE_PAID") != "1"
                or (provenance != "real" and os.environ.get("EA_PROFILING_ALLOW_DEMO_MODEL") != "1")):
            raise ProfilingRunnerError("PAID_PROFILING_NOT_AUTHORIZED")
        try:
            settings = read_env(env_file)
            base_url = settings.get("ZZZ_BASE_URL") or settings.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com"
            api_key = settings.get("ZZZ_API_KEY") or settings.get("DEEPSEEK_API_KEY") or ""
            model_name = settings.get("ZZZ_STRONG_MODEL") or settings.get("ZZZ_MODEL") or settings.get("DEEPSEEK_MODEL") or "deepseek-chat"
            max_calls = int(settings.get("ZZZ_MAX_CALLS", "12"))
            max_tokens = int(settings.get("ZZZ_MAX_TOKENS", "2000"))
            timeout = int(settings.get("ZZZ_TIMEOUT", "60"))
            client = CachedChatClient(
                base_url=base_url,
                api_key=api_key,
                model=model_name,
                cache_dir=storage / "deepseek-cache",
                max_calls=max_calls,
                max_tokens=max_tokens,
                timeout=timeout,
                transport=transport or send_chat,
            )
        except (OSError, ValueError) as exc:
            raise ProfilingRunnerError("MODEL_CONFIGURATION_INVALID") from exc
        model_id = client.model
        complete_fn = client.complete
        model_conn = "response_received"
    else:
        fixture_cli = FixtureMixedProfilingClient()
        model_id = fixture_cli.model
        complete_fn = fixture_cli.complete
        model_conn = "not_verified_fixture"

    analyzer = MixedSubmissionAnalyzer(concepts_dict, complete_fn, model_id=model_id)

    prev_cache: dict[str, list[dict[str, Any]]] = {}
    prev_dims: Optional[Mapping[str, Any]] = None
    if isinstance(previous_research_fields, Mapping):
        cache_node = previous_research_fields.get("mixed_round_cache")
        if (isinstance(cache_node, Mapping) and isinstance(cache_node.get("items"), Mapping)
                and cache_node.get("source") == model_id and cache_node.get("method_version") == MIXED_PROMPT_VERSION):
            prev_cache = dict(cache_node["items"])
        dims_node = previous_research_fields.get("profile_dimensions")
        if isinstance(dims_node, Mapping) and isinstance(dims_node.get("items"), Mapping):
            prev_dims = dims_node["items"]

    rounds: list[tuple[Any, list[dict[str, Any]]]] = []
    new_cache: dict[str, list[dict[str, Any]]] = {}

    try:
        from profiling.run_store import fingerprint as _cache_fp
        for sub_ev in submissions:
            # 缓存键同时绑定 grade_revision_id、规范化后的知识点列表与逐题/整卷评语，
            # 确保教师同分改评语或知识点别名合并后必定触发纯净重算，绝不沿用过期诊断。
            sig = _cache_fp({
                "prompt_version": MIXED_PROMPT_VERSION,
                "grade_revision_id": str(sub_ev.grade_revision_id),
                "total_score": sub_ev.total_score,
                "overall_feedback": sub_ev.overall_feedback,
                "items": [
                    {
                        "id": it.item_id,
                        "codes": list(it.concept_codes),
                        "uuids": list(it.concept_uuids),
                        "score": it.item_score,
                        "fb": it.teacher_feedback,
                    }
                    for it in sub_ev.items
                ],
            })
            g_key = f"{sub_ev.grade_revision_id}:{sig[:16]}"
            if not force_rebuild and g_key in prev_cache and isinstance(prev_cache[g_key], list) and prev_cache[g_key]:
                diag_items = deepcopy(prev_cache[g_key])
            else:
                diag_items = analyzer.analyze_submission(sub_ev)
            new_cache[g_key] = diag_items
            rounds.append((sub_ev, diag_items))
    except (ValueError, RuntimeError, OSError) as exc:
        raise ProfilingRunnerError("MIXED_PROFILING_FAILED") from exc

    beh = behavior if behavior is not None else BehaviorStats(
        submission_count=len(submissions),
        resubmission_or_correction_count=max(0, len(submissions) - 1),
        total_draft_saves=sum(s.draft_saves for s in submissions),
        recent_draft_saves=submissions[-1].draft_saves,
        last_submitted_at=submissions[-1].observed_at,
    )
    aggregated = aggregate_five_dimensions(
        rounds=rounds,
        code_to_uuid=code_to_uuid,
        concept_labels=concepts_dict,
        behavior=beh,
        self_reports=list(self_reports or []),
        previous_dimensions=prev_dims,
    )
    handoff_profile = build_handoff_compatible_profile(
        student_id=str(student_id),
        course_id=str(course_id),
        model_id=model_id,
        concepts=concepts_dict,
        rounds=rounds,
        aggregated=aggregated,
    )
    research_fields = _compose_mixed_research_fields(
        aggregated=aggregated,
        round_cache=new_cache,
        model_source=model_id,
        prompt_version=MIXED_PROMPT_VERSION,
    )

    return OnlineProfilingProjection(
        profile=handoff_profile,
        states=aggregated["states"],
        research_fields=research_fields,
        exposed_issues=tuple(aggregated["exposed_issues"]),
        observations=tuple(aggregated["observations"]),
        summaries=aggregated["concept_summaries"],
        method_kind="research_prototype",
        capability_status="connected" if model_conn == "response_received" else "unvalidated",
        method_version=MIXED_PROMPT_VERSION,
        provenance=provenance,
        model_connection=model_conn,
        profile_dimensions=aggregated["profile_dimensions"],
    )


def rebind_self_report_snapshot(fields, previous, profile_id, store):
    """Bind the existing academic evidence to the new version without exporting private self-reports."""
    from profiling_bridge import materialize_recommendation_input
    from recommendation_input import load_frozen_json
    from research_adapter import AdapterError

    source = fields.pop("recommendation_input", None)
    if not isinstance(source, dict):
        return
    try:
        artifact = load_frozen_json(store, source["profile_sha256"])
        catalog = load_frozen_json(store, source["catalog_sha256"])
        if (str(artifact.get("profile_version_id")) != str(previous["id"])
                or str(artifact.get("course_id")) != str(previous["course_id"])
                or str(artifact.get("student_id")) != str(previous["student_id"])):
            return
        artifact.update(profile_version_id=str(profile_id), version=previous["version"] + 1,
                        previous_profile_version_id=str(previous["id"]))
        if isinstance(artifact.get("profile_dimensions"), dict):
            artifact["profile_dimensions"].pop("affect_and_motivation", None)
        fields["recommendation_input"] = materialize_recommendation_input(
            store, artifact, catalog, method_version=source["method_version"], source=source["source"],
            goal_concept_ids=source.get("goal_concept_ids", []), requirements=source.get("requirements", []))
    except (OSError, KeyError, ValueError, AdapterError):
        # A missing prior snapshot must not break the student's feedback or authorize stale inputs.
        return


def refresh_self_report_in_research_fields(
    previous_research_fields: Mapping[str, Any],
    self_reports: list[Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """当学生主动提交情绪与学习动机反馈时，零模型消耗刷新当前研究画像的情绪动机槽位。"""
    from profiling.mixed_analyzer import EMOTION_LABELS, LEARNING_GOAL_LABELS

    updated = deepcopy(dict(previous_research_fields or {}))
    dims_wrapper = updated.get("profile_dimensions")
    if not isinstance(dims_wrapper, dict) or not isinstance(dims_wrapper.get("items"), dict):
        dims = {}
    else:
        dims = dims_wrapper["items"]

    if not self_reports:
        aff = {
            "status": "unknown",
            "affects_mastery_judgment": False,
            "summary_text": "暂无学生主动情绪与学习动机反馈；未填写时保持未知，不从失分推断情绪，也不因自报直接改变知识掌握结论。",
            "latest_self_report": None,
            "history_count": 0,
            "evidence_ids": [],
        }
    else:
        latest_sr = self_reports[-1]
        emo_cn = EMOTION_LABELS.get(latest_sr.emotion_state, latest_sr.emotion_state)
        goal_cn = LEARNING_GOAL_LABELS.get(latest_sr.learning_goal, latest_sr.learning_goal)
        note_suffix = f"，自述：“{latest_sr.note_text}”" if latest_sr.note_text else ""
        aff = {
            "status": "observed",
            "affects_mastery_judgment": False,
            "summary_text": f"学生主动反馈当前状态为「{emo_cn}」，学习动机目标为「{goal_cn}」{note_suffix}（独立维度展示，不直接改变知识掌握结论）。",
            "latest_self_report": {
                "evidence_id": latest_sr.evidence_id,
                "emotion_state": latest_sr.emotion_state,
                "emotion_label": emo_cn,
                "learning_goal": latest_sr.learning_goal,
                "learning_goal_label": goal_cn,
                "self_perceived_difficulty": latest_sr.self_perceived_difficulty,
                "knowledge_point_id": latest_sr.knowledge_point_id,
                "submission_id": latest_sr.submission_id,
                "note_text": latest_sr.note_text,
                "observed_at": latest_sr.observed_at,
            },
            "history_count": len(self_reports),
            "evidence_ids": [r.evidence_id for r in self_reports],
        }

    dims["affect_and_motivation"] = aff
    source_name = str((dims_wrapper or {}).get("source") or "self_report_overlay")
    method_ver = str((dims_wrapper or {}).get("method_version") or "mixed-deepseek-v1")
    updated["profile_dimensions"] = {
        "status": "observed",
        "source": source_name,
        "method_version": method_ver,
        "summary": f"五维动态学生画像（情绪与动机状态：{aff['status']}）",
        "items": dims,
    }
    return updated, dims
