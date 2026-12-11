"""Read a completed B result from the server-owned adapter store, never from HTTP input."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import stat
from uuid import UUID

from recommendation.comparison import relation_handoff
from recommendation_input import demo_path, exercise_lookup_path, prepare_versioned_context
from recommendation_presentation import build_student_recommendation_reason
from research_adapter import AdapterError, _digest


ARTIFACT_PATHS = ('output/recommendation.json', 'inputs/profile.json', 'inputs/catalog.json')
MAX_BYTES = 8_000_000


# 状态查询与实际导入共用同一文件检查；丢失或 I/O 故障可恢复，非法文件类型不可导入。
def artifact_path(root, job, relative):
    path = root / job / relative
    try:
        info = path.stat()
        if path.resolve() != path or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise AdapterError('MISSING_OR_UNSAFE_RESULT')
    except OSError as exc:
        raise AdapterError('ADAPTER_STORE_UNAVAILABLE') from exc
    return path


# 只读查询适配器日志；存储不可读与确实没有完成记录必须分别处理。
def completed_result(storage, task, actor_id):
    job = str(UUID(str(task['id'])))
    journal = demo_path(storage) / 'adapter.sqlite3'
    scope = _digest([str(task['course_id']), str(actor_id), 'recommend', job])
    try:
        with closing(sqlite3.connect(journal.as_uri() + '?mode=ro', uri=True, timeout=0.5)) as db:
            row = db.execute('SELECT status,result FROM jobs WHERE job_id=? AND idem_scope=?',
                             (job, scope)).fetchone()
    except (sqlite3.Error, OSError) as exc:
        raise AdapterError('ADAPTER_STORE_UNAVAILABLE') from exc
    if not row or row[0] not in {'recommended', 'insufficient_evidence'}:
        return None
    if not row[1]:
        raise AdapterError('INVALID_RESULT')
    for name in ARTIFACT_PATHS:
        artifact_path(journal.parent, job, name)
    return row


# 校验执行记录、冻结参数与输出文件，生成供业务端导入的推荐决策。
def read_result(storage, task, profile, actor_id):
    job = str(UUID(str(task['id'])))
    root = demo_path(storage)
    row = completed_result(storage, task, actor_id)
    if row is None:
        raise AdapterError('ADAPTER_RESULT_UNAVAILABLE')
    result = json.loads(row[1])
    refs = result["artifact_refs"]
    fixture = result["model_connection"] == "not_verified_fixture"
    if (result["job_id"] != job or result["status"] != row[0] or result["error_code"]
            or len(refs) != 1 or refs[0]["kind"] != "recommendation"
            or result["model_connection"] not in {"response_received", "not_verified_fixture"}):
        raise AdapterError("INVALID_RESULT")
    if fixture and profile["provenance"] not in {"simulated", "demo", "manual_example"}:
        raise AdapterError("FIXTURE_SCOPE_MISMATCH")

    # 文件必须位于当前任务目录内，读取前校验类型和大小。
    def contents(relative):
        path = artifact_path(root, job, relative)
        try:
            with path.open('rb') as stream:
                raw = stream.read(MAX_BYTES + 1)
        except OSError as exc:
            raise AdapterError('ADAPTER_STORE_UNAVAILABLE') from exc
        if len(raw) > MAX_BYTES:
            raise AdapterError('MISSING_OR_UNSAFE_RESULT')
        return raw

    raw = contents("output/recommendation.json")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != refs[0]["sha256"]:
        raise AdapterError("ARTIFACT_HASH_MISMATCH")
    report = json.loads(raw)
    inputs = task["input_refs"]
    research_profile = json.loads(contents("inputs/profile.json"))
    record_ids = {r.get("record_id", r["evidence_id"]) for r in profile["evidence_manifest"]}
    if any(e["record_id"] not in record_ids for e in research_profile["evidence"]):
        raise AdapterError("UNMAPPED_EVIDENCE")
    catalog = json.loads(contents("inputs/catalog.json"))
    if 'context_sha256' in inputs:
        from profiling.run_store import fingerprint
        if (fingerprint(catalog) != inputs['catalog_sha256'] or report['context_sha256'] != inputs['context_sha256']
                or any(report[k] != inputs[k] for k in ('allowed_concept_ids','goal_concept_ids','requirements'))):
            raise AdapterError('FROZEN_INPUT_MISMATCH')
    prepared = prepare_versioned_context(
        catalog, research_profile,
        profile, org_id=task["org_id"], course_id=task["course_id"], student_id=inputs["student_id"],
        expected_profile_id=inputs["profile_version_id"], expected_version=inputs["version"],
        allowed_concept_ids=report["allowed_concept_ids"], goal_concept_ids=report["goal_concept_ids"],
        requirements=report["requirements"])
    if prepared["profile_ref"]["profile_sha256"] != inputs["profile_sha256"]:
        raise AdapterError("PROFILE_HASH_MISMATCH")
    exercise_lookup_path(prepared, report)
    if report["status"] != row[0] or not report.get("recommendation_id"):
        raise AdapterError("INVALID_RESULT")
    decision = report["decision"]
    research_reason = decision["reason"]
    display_reason = research_reason
    if decision["decision"] == 'recommend':
        try:
            display_reason = build_student_recommendation_reason(
                decision["concept_ids"], research_profile, catalog
            )
        except ValueError as exc:
            raise AdapterError('INVALID_RESEARCH_PROFILE_CONTEXT') from exc
    return {"research_decision_id": report["recommendation_id"], "run_id": report["run_id"],
            "decision": decision["decision"], **relation_handoff(prepared["context"], decision),
            "reason": display_reason, "research_reason": research_reason,
            "concept_ids": decision["concept_ids"],
            "research_evidence_ids": decision["evidence_ids"], "uncertainties": decision["uncertainties"],
            "artifact_sha256": digest, "context_sha256": report["context_sha256"],
            "model_connection": result["model_connection"], "prompt_version": report.get("prompt_version"),
            "model_id": (report.get("identity") or {}).get("model"),
            "stage_models": (report.get("identity") or {}).get("stage_models", {}),
            "provenance": "simulated" if fixture else profile["provenance"]}
