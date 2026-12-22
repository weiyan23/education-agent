"""Offline Java candidate generation and projection for the V2 business layer."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys

from research_adapter import AdapterError, CurrentContext, JobContext, PaidAuthorization, Principal, ResearchAdapter, Snapshot

REPOSITORY = Path(__file__).resolve().parents[3]


class CandidateError(ValueError):
    pass


@dataclass(frozen=True)
class CandidateVersion:
    content: dict
    restricted: dict
    question_hash: str
    review: dict


@dataclass(frozen=True)
class Candidate:
    versions: tuple[CandidateVersion, ...]
    artifact_hash: str
    provenance: str = "simulated"


def build_real_snapshot(*, student_id, targets, requirement, source_text, source_id, source_hash, source_kind,
                        course_id=None, resource_kind="exercise", difficulty_label=None, assessment=None, prior_prompts=(),
                        textbook_concepts=None):
    catalog = json.loads((REPOSITORY / "config" / "java-basics.json").read_text(encoding="utf-8"))
    if textbook_concepts is not None:
        catalog.update(version="confirmed-textbook-v1", scope="本次教师确认的教材知识点", concepts=textbook_concepts)
    if not targets or not set(targets).issubset(catalog["concepts"]):
        raise CandidateError("UNKNOWN_RESEARCH_CONCEPT")
    if not requirement.strip() or not source_text.strip() or len(source_text) > 3500:
        raise CandidateError("INVALID_SOURCE_TEXT")
    catalog["concepts"] = {code: catalog["concepts"][code] for code in targets}
    catalog.update(prerequisites=[], associations=[], relation_sources={})
    return Snapshot(
        student_id, catalog, tuple(targets), source_kind, tuple(targets),
        course_id=course_id, resource_kind=resource_kind, assessment=assessment, prior_prompts=tuple(prior_prompts),
        requirements=(requirement, *((f"教学难度：{difficulty_label}",) if difficulty_label else ()), f"课程资料（版本 {source_id}，哈希 {source_hash}）：\n{source_text}"),
    )


def _workflow():
    if str(REPOSITORY) not in sys.path:
        sys.path.append(str(REPOSITORY))
    from generation.workflow import run_generation, validate_question, validate_review, DIMENSIONS
    from profiling.run_store import RunStore, fingerprint
    from recommendation.context import prepare_context, build_generation_request
    return run_generation, validate_question, validate_review, DIMENSIONS, RunStore, fingerprint, prepare_context, build_generation_request


class _FixtureResponses:
    def __init__(self, dimensions):
        self.dimensions = dimensions
        self.draft_number = 0

    def complete_validated(self, stage, prompt, validator):
        if stage == "generate_question":
            self.draft_number += 1
            result = {
                "outcome": "question", "reason": "合成样例用于验证条件判断题的流转。",
                "title": "温度提醒", "statement": "温度达到 30 度时输出 HOT，否则输出 OK。",
                "input_format": "输入一个整数温度。", "output_format": "输出 HOT 或 OK。",
                "constraints": "-50 <= 温度 <= 60",
                "samples": [{"input": "30", "output": "OK" if self.draft_number == 1 else "HOT",
                             "explanation": "温度达到 30 度，应输出 HOT。"},
                            {"input": "29", "output": "OK", "explanation": "未达到阈值。"}],
                "reference_code": "import java.util.Scanner;\npublic class Main {\n"
                                  "    public static void main(String[] args) {\n"
                                  "        int t = new Scanner(System.in).nextInt();\n"
                                  '        System.out.println(t >= 30 ? "HOT" : "OK");\n    }\n}',
                "explanation": "比较输入与阈值，等于阈值时进入 HOT 分支。",
                "coverage": [{"concept_id": "java.condition", "location": "阈值条件判断"}],
            }
            if json.loads(prompt[-1]["content"])["request"].get("resource_kind") == "lesson":
                result["lesson_text"] = "条件分支根据比较结果选择路径。温度等于阈值时应进入包含等号的分支。"
        else:
            failed = self.draft_number == 1
            result = {"question_sha256": json.loads(prompt[-1]["content"])["question_sha256"],
                      "checks": [{
                          "dimension": dimension,
                          "status": "fail" if failed and index == 0 else (
                              "not_applicable" if dimension == "combination" else "pass"),
                          "reason": "固定模拟检查。初稿的阈值样例输出错误。" if failed and index == 0 else
                                    "固定模拟检查，用于验证版本与审核流转。",
                          "location": "samples[0]" if failed and index == 0 else "整个候选",
                      } for index, dimension in enumerate(self.dimensions)]}
        validator(result)
        return result


def _project(question, review, question_hash, targets, source_id, source_hash, provenance):
    ids = list(targets.values())
    samples = "\n\n".join(
        f"样例 {number}\n输入\n{sample['input']}\n输出\n{sample['output']}\n{sample['explanation']}"
        for number, sample in enumerate(question["samples"], 1)
    )
    prompt = "\n\n".join((question["statement"], "输入格式\n" + question["input_format"],
                          "输出格式\n" + question["output_format"], "约束\n" + question["constraints"], samples))
    content = {
        "title": question["title"], "body_text": "合成样例 · 固定模型响应" if provenance == "simulated" else "",
        "questions": [{"item_id": "q1", "type": "code_text", "prompt": prompt, "language": "java",
                       "maximum_score": 100, "knowledge_point_ids": ids}],
        "knowledge_point_ids": ids,
        "source_refs": [{"resource_version_id": source_id, "locator": "课程资料版本", "content_hash": source_hash}],
    }
    restricted = {
        "answers": [{"item_id": "q1", "value": question["reference_code"], "rationale": question["explanation"]}],
        "grading_notes": ("固定模拟的六维审核\n" if provenance == "simulated" else "模型六维审核\n") + "\n".join(
            f"{check['dimension']} · {check['status']} · {check['location']} · {check['reason']}"
            for check in review["checks"]
        ),
    }
    if "lesson_text" in question:
        content["body_text"] = "\n\n".join((question["lesson_text"], "例题", question["statement"],
                                            "样例解析", samples, "解题思路", question["explanation"]))
        content["questions"] = []
        restricted["answers"] = []
    return CandidateVersion(content, restricted, question_hash, review)


def run_fixture_candidate(storage, active, *, actor_id, course_id, student_id, job_id,
                          targets, requirement, source_id, source_hash, resource_kind="exercise", difficulty_label=None):
    if set(targets) != {"java.condition"}:
        raise CandidateError("FIXTURE_TARGET_UNSUPPORTED")
    (generate, validate_question, validate_review, dimensions, Store, fingerprint,
     prepare, build) = _workflow()
    catalog = json.loads((REPOSITORY / "config" / "java-basics.json").read_text(encoding="utf-8"))
    catalog["concepts"] = {code: catalog["concepts"][code] for code in targets}
    catalog.update(prerequisites=[], associations=[], relation_sources={})
    target_ids = tuple(targets)
    principal = Principal(actor_id, course_id, frozenset({student_id}) if student_id is not None else frozenset(), frozenset(target_ids), frozenset({"generate"}))
    snapshot = Snapshot(student_id, catalog, target_ids, "test_fixture", target_ids,
                        course_id=course_id if student_id is None else None, resource_kind=resource_kind,
                        requirements=(requirement, *((f"教学难度：{difficulty_label}",) if difficulty_label else ()), f"资料版本 {source_id}，哈希 {source_hash}"))
    job = JobContext(job_id, job_id, 0, 1)
    if student_id is None:
        from recommendation.context import build_course_request
        request = build_course_request(catalog, course_id, list(target_ids), list(target_ids),
                                       list(snapshot.requirements), resource_kind)
    else:
        context = prepare(catalog, student_id=student_id, allowed_concept_ids=list(target_ids),
                          goal_concept_ids=list(target_ids), requirements=list(snapshot.requirements), profile=None)
        request = build(context, selected_concept_ids=list(target_ids), reason="教师直接指定目标与要求")


    def fixture_transport(argv, *, cwd, timeout):
        output = Path(argv[argv.index("--output") + 1])
        with Store(output, {"kind": "synthetic-v2-generation", "request": fingerprint(request)}, 4) as store:
            generate(store, _FixtureResponses(dimensions), request)
        return subprocess.CompletedProcess(argv, 0)

    try:
        adapter = ResearchAdapter(storage, lambda *_: CurrentContext(0, 1, active()),
                                  repository=REPOSITORY, interpreter=Path(sys.executable),
                                  transport=fixture_transport, fixture_transport=True)
        result = adapter.run("generate", principal, snapshot, job, mode="fixture", max_calls=4)
        if result.status != "needs_review" or result.model_connection != "not_verified_fixture":
            raise CandidateError(result.error_code or "FIXTURE_CANDIDATE_UNAVAILABLE")
        artifact, = result.artifact_refs
        report = adapter.read_generation(principal, snapshot, job, artifact)
        if report["request_sha256"] != fingerprint(request):
            raise CandidateError("ARTIFACT_MISMATCH")
        return _candidate(report, artifact.sha256, targets, source_id, source_hash, "simulated", resource_kind)
    except AdapterError as error:
        raise CandidateError(error.code) from error


def _candidate(report, artifact_hash, targets, source_id, source_hash, provenance, resource_kind="exercise", snapshot=None):
    _, validate_question, validate_review, _, _, fingerprint, _, _ = _workflow()
    request = {"target_concept_ids": list(targets), "resource_kind": resource_kind}
    if snapshot and snapshot.assessment:
        request.update(assessment=snapshot.assessment, requirements=snapshot.requirements,
                       prior_prompts=list(snapshot.prior_prompts))
    versions = []
    for version in report["versions"]:
        question, review = version["question"], version["review"]
        validate_question(request, question, draft=version is not report["versions"][-1])
        validate_review(request, question, review)
        if version["version"] != len(versions) + 1 or version["question_sha256"] != fingerprint(question):
            raise CandidateError("ARTIFACT_MISMATCH")
        if snapshot and snapshot.assessment:
            from generation.assessment import project
            content, restricted = project(snapshot.assessment, question["items"], targets,
                                          snapshot.requirements[-1].partition("\n")[2], source_id, source_hash)
            restricted["grading_notes"] = "模型六维审核\n" + "\n".join(
                f"{c['dimension']} · {c['status']} · {c['location']} · {c['reason']}" for c in review["checks"])
            versions.append(CandidateVersion(content, restricted, version["question_sha256"], review))
        else:
            versions.append(_project(question, review, version["question_sha256"], targets, source_id, source_hash, provenance))
    if not 1 <= len(versions) <= 2 or any(check["status"] == "fail" for check in versions[-1].review["checks"]):
        raise CandidateError("CANDIDATE_UNAVAILABLE")
    return Candidate(tuple(versions), artifact_hash, provenance)


def assemble_assessment(plan, versions: list[CandidateVersion], targets: dict) -> Candidate:
    """Bind accepted, independent item reviews to one ordered teacher draft."""
    _, _, _, dimensions, _, fingerprint, _, _ = _workflow()
    from generation.assessment import is_duplicate, item_plan, package, single_plan

    specs = item_plan(plan)
    if len(specs) != len(versions):
        raise CandidateError("INCOMPLETE_ASSESSMENT")
    questions, answers, reviews, notes = [], [], [], []
    source = versions[0].content["source_refs"][0]
    for index, (version, spec) in enumerate(zip(versions, specs)):
        content = version.content
        if (content.get("assessment") != single_plan(plan, index)
                or content["source_refs"] != [source]
                or len(content["questions"]) != 1 or len(version.restricted["answers"]) != 1):
            raise CandidateError("ARTIFACT_MISMATCH")
        question = content["questions"][0]
        answer = version.restricted["answers"][0]
        if (question["item_id"] != answer["item_id"] or question["type"] != spec["type"]
                or question["maximum_score"] != spec["points"]
                or question.get("difficulty", spec["difficulty"]) != spec["difficulty"]
                or len(question["knowledge_point_ids"]) != 1
                or question["knowledge_point_ids"][0] not in targets.values()
                or version.review["question_sha256"] != version.question_hash):
            raise CandidateError("ARTIFACT_MISMATCH")
        if is_duplicate(question["prompt"], [q["prompt"] for q in questions]):
            raise CandidateError("DUPLICATE_QUESTION")
        checks = version.review["checks"]
        if (len(checks) != len(dimensions) or {c["dimension"] for c in checks} != set(dimensions)
                or any(c["status"] not in ("pass", "uncertain", "not_applicable") for c in checks)):
            raise CandidateError("CANDIDATE_UNAVAILABLE")
        key = f"q{index + 1}"
        questions.append(dict(question, item_id=key))
        answers.append(dict(answer, item_id=key))
        reviews.append(dict(item_id=key, **version.review))
        notes.append(f"第 {index + 1} 题 · " + version.restricted["grading_notes"])
    content, restricted = package(plan, questions, answers, source["resource_version_id"], source["content_hash"])
    if set(content["knowledge_point_ids"]) != set(targets.values()):
        raise CandidateError("INCOMPLETE_ASSESSMENT")
    restricted["grading_notes"] = "\n\n".join(notes)
    digest = fingerprint(dict(plan=plan, items=[v.question_hash for v in versions]))
    summary = []
    for dimension in dimensions:
        rows = [next(c for c in review["checks"] if c["dimension"] == dimension) for review in reviews]
        states = {row["status"] for row in rows}
        status = "uncertain" if "uncertain" in states else "pass" if "pass" in states else "not_applicable"
        summary.append(dict(dimension=dimension, status=status, location="逐题审核",
                            reason="\n".join(f"第{i}题 {row['reason']}" for i, row in enumerate(rows, 1))))
    review = dict(question_sha256=digest, checks=summary, item_reviews=reviews)
    merged = CandidateVersion(content, restricted, digest, review)
    return Candidate((merged,), fingerprint(dict(content=content, restricted=restricted, review=review)), "real")


def run_real_candidate(storage, active, *, actor_id, course_id, job_id, snapshot,
                       targets, source_id, source_hash, env_file, max_calls, generation_budget=None):
    principal = Principal(actor_id, course_id, frozenset({snapshot.student_id}) if snapshot.student_id is not None else frozenset(),
                          frozenset(targets), frozenset({"generate"}))
    job = JobContext(job_id, job_id, 0, 1)
    fingerprint = ResearchAdapter.input_fingerprint("generate", principal, snapshot, job, max_calls)
    authorization = PaidAuthorization(job_id, actor_id, job_id, "generate", fingerprint,
                                      max_calls, datetime.now(timezone.utc) + timedelta(minutes=2))
    try:
        adapter = ResearchAdapter(storage, lambda *_: CurrentContext(0, 1, active()),
                                  repository=REPOSITORY, interpreter=Path(sys.executable), env_file=env_file,
                                  stream_generation=True, generation_budget=generation_budget)
        result = adapter.run("generate", principal, snapshot, job, mode="execute",
                             max_calls=max_calls, authorization=authorization)
        if result.status == "unknown":
            raise CandidateError("JOB_OUTCOME_UNKNOWN")
        if result.status != "needs_review" or result.model_connection != "response_received":
            raise CandidateError(result.error_code or "GENERATION_" + result.status.upper())
        artifact, = result.artifact_refs
        report = adapter.read_generation(principal, snapshot, job, artifact)
        return _candidate(report, artifact.sha256, targets, source_id, source_hash, "real", snapshot.resource_kind, snapshot)
    except AdapterError as error:
        raise CandidateError(error.code) from error
    except (OSError, TypeError, KeyError, ValueError) as error:
        if isinstance(error, CandidateError):
            raise
        raise CandidateError("GENERATION_RESULT_UNAVAILABLE") from error
