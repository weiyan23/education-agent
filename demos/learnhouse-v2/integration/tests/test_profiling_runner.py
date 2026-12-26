"""V2 在线 Java 研究画像接入、双轮增量演示、重复事件幂等与改分重建测试套件。

严格禁止外网 socket 连接，仅使用可控离线 fixture 响应验证全链路。
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from jsonschema import Draft202012Validator, FormatChecker

INTEGRATION_DIR = Path(__file__).resolve().parents[1]
REPOSITORY = Path(__file__).resolve().parents[4]
EDUCATION_DIR = REPOSITORY / "demos" / "learnhouse-v2" / "upstream" / "learnhouse" / "apps" / "api" / "src" / "education"

for p in (str(INTEGRATION_DIR), str(REPOSITORY)):
    if p not in sys.path:
        sys.path.insert(0, p)

from profiling_runner import (
    ProfilingRunnerError,
    build_supported_java_evidence,
    run_fixture_profiling,
)
from research_adapter import AdapterError


def _load_business_module(allow_evidence_read_fn):
    """在未安装 FastAPI 的离线环境中隔离加载真实 business.py。"""
    class _StubHTTPException(Exception):
        def __init__(self, status_code=400, detail=None):
            self.status_code = status_code
            self.detail = detail
            super().__init__(str(detail))

    def _to_jsonable(obj):
        if isinstance(obj, dict):
            return {str(k): _to_jsonable(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [_to_jsonable(x) for x in obj]
        if isinstance(obj, datetime):
            return obj.isoformat()
        return obj

    fastapi_mod = types.ModuleType("fastapi")
    fastapi_mod.HTTPException = _StubHTTPException
    encoders_mod = types.ModuleType("fastapi.encoders")
    encoders_mod.jsonable_encoder = _to_jsonable

    src_pkg = types.ModuleType("src")
    edu_pkg = types.ModuleType("src.education")
    edu_pkg.__path__ = [str(EDUCATION_DIR)]
    sec_mod = types.ModuleType("src.education.security")

    async def _require_course(db, actor, course_id, action=None, class_id=None, student_id=None):
        if action == "evidence.read" and not allow_evidence_read_fn():
            raise _StubHTTPException(403, {"code": "SCOPE_DENIED", "message": "无权查看依据原文"})
        return True

    def _fail(code, status_code=400, message=""):
        raise _StubHTTPException(status_code, {"code": code, "message": message})

    sec_mod.require_course = _require_course
    sec_mod.allowed_class_ids = lambda *a, **k: []
    sec_mod.fail = _fail

    saved = {k: sys.modules.get(k) for k in ("fastapi", "fastapi.encoders", "src", "src.education", "src.education.security", "src.education.business", "src.education.personal_practice")}
    sys.modules["fastapi"] = fastapi_mod
    sys.modules["fastapi.encoders"] = encoders_mod
    sys.modules["src"] = src_pkg
    sys.modules["src.education"] = edu_pkg
    sys.modules["src.education.security"] = sec_mod
    try:
        spec = importlib.util.spec_from_file_location("src.education.business", str(EDUCATION_DIR / "business.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod, _StubHTTPException
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


class _MappingResult:
    def __init__(self, rows_list):
        self._rows = rows_list

    def mappings(self):
        return self

    def all(self):
        return [dict(r) for r in self._rows]

    def first(self):
        return dict(self._rows[0]) if self._rows else None


class _DummyDB:
    """轻量级内存伪数据库，覆盖 business.project_grade 与 learning_state 的 SQL 语句与不可变事实语义。"""

    def __init__(self, kp_uuid: str, binding1_id: str, binding2_id: str):
        self.kp_uuid = kp_uuid
        self.kps = [{"id": kp_uuid, "code": "java.condition", "label": "条件判断", "version": "java-basics-pilot-v3"}]
        self.resource_versions = {}
        self.bindings = {
            binding1_id: {"id": binding1_id, "title": "条件判断第一轮练习"},
            binding2_id: {"id": binding2_id, "title": "条件判断第二轮巩固"},
        }
        self.submissions = {}
        self.evaluations = {}
        self.attempts = {}
        self.rubric_versions = {}
        self.review_requests = []
        self.grade_revisions = []
        self.evidence_events = []
        self.task_runs = []
        self.profile_versions = []
        self.recommendations = []
        self.outbox = []
        self._seq = 0

    def _next_ts(self):
        self._seq += 1
        return datetime(2026, 12, 9, 10, 0, self._seq, tzinfo=timezone.utc)

    def _effective_grades(self, org_id, course_id, student_id):
        superseded = {str(g["supersedes_id"]) for g in self.grade_revisions if g.get("supersedes_id")}
        return [
            g
            for g in self.grade_revisions
            if g["org_id"] == org_id
            and g["course_id"] == course_id
            and g["student_id"] == student_id
            and str(g["id"]) not in superseded
        ]

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        p = dict(params or {})
        if "pg_advisory_xact_lock" in sql:
            return _MappingResult([])
        if "FROM public.course" in sql:
            return _MappingResult([{"id": p["id"], "org_id": p["org"], "title": "Java程序设计课程"}])
        if "FROM ea.profile_version" in sql and "trigger_event_key=:key" in sql:
            hit = [
                pv for pv in self.profile_versions
                if pv["org_id"] == p["org"] and pv["course_id"] == p["course"]
                and pv["student_id"] == p["student"] and pv["trigger_event_key"] == p["key"]
            ]
            return _MappingResult(hit[:1])
        if "FROM ea.profile_version" in sql and "ORDER BY version DESC LIMIT 1" in sql:
            hit = [
                pv for pv in self.profile_versions
                if pv["org_id"] == p["org"] and pv["course_id"] == p["course"]
                and pv["student_id"] == p["student"]
            ]
            hit.sort(key=lambda x: x["version"], reverse=True)
            return _MappingResult(hit[:1])
        if "FROM ea.resource_version" in sql and "FROM ea.knowledge_point" not in sql:
            row = self.resource_versions.get(str(p["id"]))
            return _MappingResult([row] if row else [])
        if "FROM ea.assignment_binding" in sql and "NOT EXISTS" not in sql:
            row = self.bindings.get(str(p.get("id")))
            return _MappingResult([row] if row else [])
        if "FROM ea.assignment_binding" in sql and "NOT EXISTS" in sql:
            return _MappingResult([])
        if "FROM ea.evaluation" in sql:
            row = self.evaluations.get(str(p["id"]))
            return _MappingResult([row] if row else [])
        if "INSERT INTO ea.evidence_event" in sql:
            for existing in self.evidence_events:
                if (
                    existing["org_id"] == p["org"]
                    and existing["source_event_key"] == p["key"]
                    and str(existing["knowledge_point_id"]) == str(p["kp"])
                ):
                    return _MappingResult([])
            ts = self._next_ts()
            is_obs = "'observation'" in sql
            rec = {
                "id": str(uuid4()),
                "org_id": p["org"],
                "course_id": p["course"],
                "student_id": p["student"],
                "knowledge_point_id": str(p["kp"]),
                "grade_revision_id": None if is_obs else str(p["grade"]),
                "source_type": "observation" if is_obs else "effective_grade",
                "provenance": p["prov"],
                "judgment_source": "self_report" if is_obs else p["source"],
                "source_event_key": p["key"],
                "summary": json.loads(p["summary"]),
                "observed_at": ts,
                "created_at": ts,
            }
            self.evidence_events.append(rec)
            return _MappingResult([{"id": rec["id"], "observed_at": ts}] if "RETURNING" in sql else [])
        if "FROM ea.evidence_event" in sql and "source_type='observation'" in sql:
            hit = [
                e for e in sorted(self.evidence_events, key=lambda x: x["created_at"])
                if e["org_id"] == p["org"]
                and e["course_id"] == p["course"]
                and e["student_id"] == p["student"]
                and e["source_type"] == "observation"
                and e["judgment_source"] == "self_report"
            ]
            return _MappingResult(hit)
        if "FROM ea.evidence_event WHERE org_id=:org AND source_event_key=:key" in sql:
            hit = [
                {"id": e["id"], "observed_at": e["observed_at"]}
                for e in self.evidence_events
                if e["org_id"] == p["org"]
                and e["source_event_key"] == p["key"]
                and str(e["knowledge_point_id"]) == str(p["kp"])
            ]
            return _MappingResult(hit[:1])
        if "FROM ea.evidence_event e JOIN ea.grade_revision g" in sql:
            eff_by_id = {str(g["id"]): g for g in self._effective_grades(p["org"], p["course"], p["student"])}
            joined = []
            for e in sorted(self.evidence_events, key=lambda x: x["created_at"]):
                g = eff_by_id.get(str(e["grade_revision_id"]))
                if g is not None:
                    joined.append({
                        "id": e["id"],
                        "knowledge_point_id": e["knowledge_point_id"],
                        "grade_revision_id": e["grade_revision_id"],
                        "observed_at": e["observed_at"],
                        "submission_id": g["submission_id"],
                        "evaluation_id": g["evaluation_id"],
                        "revision": g["revision"],
                        "grade_effective_at": g.get("effective_at") or g.get("created_at"),
                    })
            return _MappingResult(joined)
        if "FROM ea.evidence_event WHERE id=:id" in sql:
            keys = ("id", "knowledge_point_id", "source_type", "provenance", "judgment_source", "summary", "observed_at", "grade_revision_id")
            hit = [
                {k: e[k] for k in keys} for e in self.evidence_events
                if str(e["id"]) == str(p["id"]) and e["org_id"] == p["org"] and e["student_id"] == p["student"]
            ]
            return _MappingResult(hit[:1])
        if "FROM ea.knowledge_point" in sql:
            return _MappingResult(self.kps)
        if "FROM ea.submission s JOIN ea.attempt a" in sql:
            row = self.submissions.get(str(p["id"]))
            return _MappingResult([row] if row else [])
        if "FROM ea.submission s" in sql and "NOT EXISTS (SELECT 1 FROM ea.grade_revision g WHERE g.submission_id=s.id)" in sql:
            graded_sub_ids = {str(g["submission_id"]) for g in self.grade_revisions}
            pending = []
            for s in self.submissions.values():
                if (
                    s.get("org_id", 1) == p["org"]
                    and s["course_id"] == p["course"]
                    and s["student_id"] == p["student"]
                    and str(s["id"]) not in graded_sub_ids
                ):
                    b_info = self.bindings.get(str(s.get("binding_id")), {})
                    pending.append({
                        "id": s["id"],
                        "submission_id": s["id"],
                        "submitted_at": s.get("accepted_at") or self._next_ts(),
                        "usergroup_id": 1,
                        "personal_practice": (b_info.get("rules_snapshot") or {}).get("personal_practice"),
                        "title": b_info.get("title") or "课程作业",
                    })
            return _MappingResult(pending)
        if "FROM ea.submission WHERE org_id=:org" in sql:
            rows_s = list(self.submissions.values())
            return _MappingResult([{"provenance": rows_s[-1].get("provenance", "demo")}] if rows_s else [])
        if "FROM ea.attempt WHERE id=:id" in sql:
            row = self.attempts.get(str(p["id"]))
            return _MappingResult([row] if row else [])
        if "FROM ea.rubric_version WHERE id=:id" in sql:
            row = self.rubric_versions.get(str(p["id"]))
            return _MappingResult([row] if row else [])
        if "FROM ea.review_request WHERE org_id=:org" in sql:
            hit = [
                r for r in self.review_requests
                if r.get("org_id") == p["org"]
                and r.get("course_id") == p["course"]
                and r.get("student_id") == p["student"]
            ]
            return _MappingResult(hit)
        if "INSERT INTO ea.task_run" in sql:
            self.task_runs.append({"id": p["id"], "operation": p.get("op", "profile_update"), "idempotency_key": p["key"]})
            return _MappingResult([])
        if "INSERT INTO ea.profile_version" in sql:
            self.profile_versions.append({
                "id": p["id"],
                "org_id": p["org"],
                "course_id": p["course"],
                "student_id": p["student"],
                "version": p["version"],
                "previous_version_id": p["previous"],
                "trigger_type": p.get("trigger", "rebuild"),
                "trigger_event_key": p["key"],
                "trigger_grade_id": p.get("grade"),
                "task_id": p["task"],
                "method_kind": p["mk"],
                "capability_status": p["cs"],
                "method_version": p["mv"],
                "provenance": p["prov"],
                "evidence_manifest": json.loads(p["evidence"]),
                "states": json.loads(p["states"]),
                "research_fields": json.loads(p["rf"]),
            })
            return _MappingResult([])
        if "INSERT INTO ea.recommendation_version" in sql:
            self.recommendations.append({"id": p["id"], "profile_version_id": p["profile"], "state": p["state"]})
            return _MappingResult([])
        if "INSERT INTO ea.outbox_event" in sql:
            self.outbox.append({"grade_revision_id": p.get("grade"), "payload": json.loads(p["payload"])})
            return _MappingResult([])
        if "FROM ea.grade_revision g JOIN ea.evaluation e" in sql:
            eff = self._effective_grades(p["org"], p["course"], p["student"])
            out = []
            for g in eff:
                ev = self.evaluations[str(g["evaluation_id"])]
                out.append({"id": g["id"], "score": ev["score"], "maximum_score": ev["maximum_score"], "source": ev["source"]})
            return _MappingResult(out)
        raise AssertionError(f"Unhandled SQL in _DummyDB: {sql}")


class ProfilingRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.storage = Path(self.tmpdir.name) / "profiling-jobs"
        self.kp_uuid = "11111111-1111-1111-1111-111111111111"
        self.kp_map = {self.kp_uuid: "java.condition"}
        self.code_to_uuid = {"java.condition": self.kp_uuid}
        self.socket_patch = patch.object(
            socket.socket,
            "connect",
            side_effect=AssertionError("Offline test must never open network sockets"),
        )
        self.socket_patch.start()

    def tearDown(self):
        self.socket_patch.stop()
        self.tmpdir.cleanup()

    def _make_ev(self, *, ev_id, sub_id, grade_id, title, program, score, max_score=100, rev=1):
        sub = {
            "id": sub_id,
            "provenance": "demo",
            "answer_snapshot": {"answers": [{"item_id": "q1", "value": program}]},
        }
        rv = {
            "id": f"rv-{sub_id}",
            "resource_id": f"res-{sub_id}",
            "version": 1,
            "content": {
                "title": title,
                "knowledge_point_ids": [self.kp_uuid],
                "questions": [
                    {
                        "item_id": "q1",
                        "type": "code_text",
                        "language": "java",
                        "prompt": "温度达到 30 度时输出 HOT，否则输出 OK。",
                        "maximum_score": max_score,
                        "knowledge_point_ids": [self.kp_uuid],
                    }
                ],
            },
        }
        grade = {
            "id": grade_id,
            "revision": rev,
            "created_at": datetime(2026, 12, 9, 10, rev, tzinfo=timezone.utc),
        }
        evaluation = {
            "source": "teacher",
            "score": score,
            "maximum_score": max_score,
        }
        return build_supported_java_evidence(
            evidence_id=ev_id,
            submission_row=sub,
            resource_version_row=rv,
            grade_revision_row=grade,
            evaluation_row=evaluation,
            kp_uuid_to_code=self.kp_map,
            problem_title=title,
            binding_id=f"bind-{sub_id}",
        )

    def test_formatting_deduction_and_an_unrelated_comparison_are_not_a_boundary_diagnosis(self):
        row = self._make_ev(ev_id="format", sub_id="one", grade_id="grade", title="温度提醒",
            program='if (t > 100) return; if (t >= 30) System.out.print("HOT ");', score=99)
        result = run_fixture_profiling(self.storage, lambda: True, actor_id="teacher", course_id="1",
            worker_student_id="101", job_id="format-control", evidences=[row], latest_evidence=row,
            code_to_uuid=self.code_to_uuid)
        self.assertEqual(result.exposed_issues, ())
        self.assertEqual(result.states[self.kp_uuid]["state"], "unknown")

    def test_multi_point_submission_uses_distinct_scoped_grade_evidence(self):
        from profiling_runner import freeze_online_projection
        boolean_id = str(uuid4())
        sub_id, grade_id = str(uuid4()), str(uuid4())
        codes = {"java.condition":self.kp_uuid, "java.boolean":boolean_id}
        questions = [dict(item_id="q1", type="code_text", language="java", maximum_score=100,
                          prompt="成绩达到 60 分时输出 OK", knowledge_point_ids=[self.kp_uuid]),
                     dict(item_id="q2", type="code_text", language="java", maximum_score=100,
                          prompt="返回两个条件的逻辑与", knowledge_point_ids=[boolean_id])]
        events = [dict(id=str(uuid4()), knowledge_point_id=pid, submission_id=sub_id) for pid in codes.values()]
        row = build_supported_java_evidence(evidence_id=events[0]["id"],
            submission_row={"id":sub_id, "provenance":"demo", "answer_snapshot":{"answers":[
                {"item_id":"q1","value":"if (n > 60) return true;"}, {"item_id":"q2","value":"return a && b;"}]}},
            resource_version_row={"content":{"questions":questions}},
            grade_revision_row={"id":grade_id, "revision":1},
            evaluation_row={"score":150, "maximum_score":200, "details":{"item_scores":[
                {"item_id":"q1","score":50},{"item_id":"q2","score":100}]}},
            kp_uuid_to_code={value:key for key,value in codes.items()})
        result = run_fixture_profiling(self.storage, lambda: True, actor_id="teacher", course_id="1",
            worker_student_id="101", job_id="multi-point", evidences=[row], latest_evidence=row, code_to_uuid=codes)
        handoff, fields = freeze_online_projection(result, events, codes, store=self.storage, course_id=1,
            student_id=101, version_id=str(uuid4()), previous=None, provenance="demo")
        self.assertEqual(len(handoff["evidence_manifest"]), 2)
        self.assertEqual([x["evidence_id"] for x in fields["exposed_issues"]["items"]], [events[0]["id"]])
        self.assertEqual(handoff["ea_states"][boolean_id]["state"], "good")
        self.assertEqual(handoff["ea_states"][boolean_id]["evidence_ids"], [events[1]["id"]])

    def test_unsupported_boolean_question_is_ignored_cleanly(self):
        res = build_supported_java_evidence(
            evidence_id="ev-bool",
            submission_row={"id": "sub-b", "provenance": "demo", "answer_snapshot": {"answers": [{"item_id": "q1", "value": True}]}},
            resource_version_row={
                "id": "rv-b",
                "content": {
                    "knowledge_point_ids": [self.kp_uuid],
                    "questions": [{"item_id": "q1", "type": "boolean", "prompt": "a>b?", "maximum_score": 10}],
                },
            },
            grade_revision_row={"id": "g-b", "revision": 1},
            evaluation_row={"source": "rule", "score": 10, "maximum_score": 10},
            kp_uuid_to_code=self.kp_map,
        )
        self.assertIsNone(res)

    def test_two_rounds_incremental_and_grade_revision_rebuild(self):
        # 第1轮作答：遗漏 >= 等号，评分 60/100
        ev1 = self._make_ev(
            ev_id="ev-uuid-1",
            sub_id="sub-uuid-1",
            grade_id="grade-uuid-1",
            title="温度提醒第一轮",
            program='if (t > 30) System.out.println("HOT"); else System.out.println("OK");',
            score=60,
        )
        self.assertIsNotNone(ev1)

        proj_v1 = run_fixture_profiling(
            self.storage,
            lambda: True,
            actor_id="svc-1",
            course_id="1",
            worker_student_id="v2-1-101",
            job_id="job-v1",
            evidences=[ev1],
            latest_evidence=ev1,
            code_to_uuid=self.code_to_uuid,
        )
        self.assertEqual(proj_v1.method_kind, "research_prototype")
        self.assertEqual(proj_v1.states[self.kp_uuid]["state"], "bad")
        self.assertEqual(len(proj_v1.observations), 1)
        self.assertEqual(len(proj_v1.exposed_issues), 1)
        issue_1 = proj_v1.exposed_issues[0]
        self.assertEqual(issue_1["evidence_id"], "ev-uuid-1")
        self.assertEqual(issue_1["submission_id"], "sub-uuid-1")
        self.assertIn("温度提醒第一轮", issue_1["problem_title"])
        self.assertIn("`>`", issue_1["issue_description"])

        # 重复提交同一个 job_id，校验 ResearchAdapter 幂等返回相同产物不重算
        proj_v1_dup = run_fixture_profiling(
            self.storage,
            lambda: True,
            actor_id="svc-1",
            course_id="1",
            worker_student_id="v2-1-101",
            job_id="job-v1",
            evidences=[ev1],
            latest_evidence=ev1,
            code_to_uuid=self.code_to_uuid,
        )
        self.assertEqual(proj_v1_dup.states, proj_v1.states)

        # 第2轮作答：学生打开推荐练习并用 >= 修复边界，评分 100/100 -> 增量产出 v2
        ev2 = self._make_ev(
            ev_id="ev-uuid-2",
            sub_id="sub-uuid-2",
            grade_id="grade-uuid-2",
            title="条件边界巩固第二轮",
            program='if (t >= 30) System.out.println("HOT"); else System.out.println("OK");',
            score=100,
        )
        proj_v2 = run_fixture_profiling(
            self.storage,
            lambda: True,
            actor_id="svc-1",
            course_id="1",
            worker_student_id="v2-1-101",
            job_id="job-v2",
            evidences=[ev1, ev2],
            latest_evidence=ev2,
            code_to_uuid=self.code_to_uuid,
            base_snapshot=proj_v1.profile,
        )
        # 增量保留 v1 的 Bad 观察并追加 v2 的 Good 观察
        self.assertEqual(len(proj_v2.observations), 2)
        self.assertEqual(proj_v2.summaries["java.condition"]["counts"], {"Bad": 1, "Good": 1})
        self.assertEqual(proj_v2.states[self.kp_uuid]["state"], "conflict")
        # 依然能够指给下游第1题暴露的具体问题并回查 ev-uuid-1
        self.assertEqual([i["evidence_id"] for i in proj_v2.exposed_issues], ["ev-uuid-1"])

        # 教师改分事件：修订第1轮成绩为 100/100（复核确认有效方案），触发 force_rebuild=True
        ev1_revised = self._make_ev(
            ev_id="ev-uuid-1-rev2",
            sub_id="sub-uuid-1",
            grade_id="grade-uuid-1-rev2",
            title="温度提醒第一轮",
            program='if (t > 30) System.out.println("HOT"); else System.out.println("OK");',
            score=100,
            rev=2,
        )
        proj_v3 = run_fixture_profiling(
            self.storage,
            lambda: True,
            actor_id="svc-1",
            course_id="1",
            worker_student_id="v2-1-101",
            job_id="job-v3",
            evidences=[ev1_revised, ev2],
            latest_evidence=ev1_revised,
            code_to_uuid=self.code_to_uuid,
            base_snapshot=proj_v2.profile,
            force_rebuild=True,
        )
        # 改分后旧的 Bad 推断被清理，纯净重建为全正向观察
        self.assertEqual(proj_v3.summaries["java.condition"]["counts"], {"Good": 2})
        self.assertEqual(proj_v3.states[self.kp_uuid]["state"], "good")
        self.assertEqual(proj_v3.exposed_issues, ())


def _run_coro(coro):
    """在严禁任何 socket 创建（含 Windows Proactor self-pipe）的情况下步进执行纯同步协程。"""
    try:
        while True:
            coro.send(None)
    except StopIteration as stop:
        return stop.value


class BusinessProfilingIntegrationTests(unittest.TestCase):
    """端到端验证 business.project_grade、learning_state 与 OpenAPI LearningStateView Schema 合规性。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.socket_patch = patch.object(
            socket.socket,
            "connect",
            side_effect=AssertionError("Offline test must never open network sockets"),
        )
        self.socket_patch.start()
        self.allow_evidence_read = True
        self.business, self.HTTPException = _load_business_module(lambda: self.allow_evidence_read)
        schemas = json.loads((EDUCATION_DIR / "business_schema.json").read_text(encoding="utf-8"))
        self.state_validator = Draft202012Validator(
            {**schemas["components"]["schemas"]["LearningStateView"], "components": schemas["components"]},
            format_checker=FormatChecker(),
        )
        self.kp_uuid = str(uuid4())
        self.binding1_id = str(uuid4())
        self.binding2_id = str(uuid4())
        self.rv1_id = str(uuid4())
        self.rv2_id = str(uuid4())
        self.sub1_id = str(uuid4())
        self.sub2_id = str(uuid4())
        self.eval1_id = str(uuid4())
        self.eval2_id = str(uuid4())
        self.eval1_rev2_id = str(uuid4())
        self.grade1_id = str(uuid4())
        self.grade2_id = str(uuid4())
        self.grade1_rev2_id = str(uuid4())
        # The multi-class SQL query is covered separately using a real PostgreSQL instance.
        async def progress(*args):
            return []
        stub = types.ModuleType("src.education.learning_progress")
        async def allowed(*args):
            return {str(g["id"]) for g in self.db.grade_revisions}
        async def teacher_trace(*args):
            return None
        trace_module = types.ModuleType("src.education.recommendation_import")
        trace_module.teacher_trace = teacher_trace
        self.enterContext(patch.dict(sys.modules, {trace_module.__name__: trace_module}))
        stub.learning_progress = progress
        stub.visible_grade_ids = allowed
        self.enterContext(patch.dict(sys.modules, {stub.__name__: stub}))
        self.actor = SimpleNamespace(org_id=1, service_id="svc-worker-1", principal_id=9, role="teacher", user_id=9)
        self.db = _DummyDB(self.kp_uuid, self.binding1_id, self.binding2_id)
        self._seed_course_data()

    def tearDown(self):
        self.socket_patch.stop()
        self.tmpdir.cleanup()

    def _seed_course_data(self):
        self.db.resource_versions[self.rv1_id] = {
            "id": self.rv1_id,
            "resource_id": str(uuid4()),
            "version": 1,
            "content": {
                "title": "条件判断第一轮练习",
                "knowledge_point_ids": [self.kp_uuid],
                "questions": [{
                    "item_id": "q1",
                    "type": "code_text",
                    "language": "java",
                    "prompt": "温度达到30度输出HOT，否则输出OK。",
                    "maximum_score": 100,
                    "knowledge_point_ids": [self.kp_uuid],
                }],
            },
        }
        self.db.resource_versions[self.rv2_id] = {
            "id": self.rv2_id,
            "resource_id": str(uuid4()),
            "version": 1,
            "content": {
                "title": "条件判断第二轮巩固",
                "knowledge_point_ids": [self.kp_uuid],
                "questions": [{
                    "item_id": "q1",
                    "type": "code_text",
                    "language": "java",
                    "prompt": "使用 >= 修复温度达到30度的边界判断。",
                    "maximum_score": 100,
                    "knowledge_point_ids": [self.kp_uuid],
                }],
            },
        }
        self.db.submissions[self.sub1_id] = {
            "id": self.sub1_id,
            "course_id": 7,
            "student_id": 101,
            "resource_version_id": self.rv1_id,
            "binding_id": self.binding1_id,
            "provenance": "demo",
            "answer_snapshot": {"answers": [{"item_id": "q1", "value": 'if (t > 30) System.out.println("HOT"); else System.out.println("OK");'}]},
        }
        self.db.submissions[self.sub2_id] = {
            "id": self.sub2_id,
            "course_id": 7,
            "student_id": 101,
            "resource_version_id": self.rv2_id,
            "binding_id": self.binding2_id,
            "provenance": "demo",
            "answer_snapshot": {"answers": [{"item_id": "q1", "value": 'if (t >= 30) System.out.println("HOT"); else System.out.println("OK");'}]},
        }
        self.db.evaluations[self.eval1_id] = {"source": "teacher", "score": 60, "maximum_score": 100}
        self.db.evaluations[self.eval2_id] = {"source": "teacher", "score": 100, "maximum_score": 100}
        self.db.evaluations[self.eval1_rev2_id] = {"source": "teacher", "score": 100, "maximum_score": 100}

    def test_unconfigured_defaults_to_rule_statistics(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("EA_PROFILING_FIXTURE_COURSE_ID", None)
            os.environ.pop("EA_PROFILING_ENV_FILE", None)
            g1 = {"id": self.grade1_id, "submission_id": self.sub1_id, "evaluation_id": self.eval1_id, "revision": 1, "supersedes_id": None, "org_id": 1, "course_id": 7, "student_id": 101, "created_at": datetime.now(timezone.utc)}
            self.db.grade_revisions.append(g1)
            _run_coro(self.business.project_grade(self.db, self.actor, self.db.submissions[self.sub1_id], g1))
            view = _run_coro(self.business.learning_state(self.db, self.actor, 7, 101))
            self.state_validator.validate(view)
            self.assertEqual(view["method_kind"], "rule_statistics")
            self.assertEqual(view["runtime_capability_status"], "unconfigured")
            self.assertEqual(view["states"][self.kp_uuid]["state"], "unknown")

    def test_end_to_end_v1_idempotent_v2_rebuild_v3_and_redaction(self):
        env_patch = {
            "EA_PROFILING_FIXTURE_COURSE_ID": "7",
            "EA_PROFILING_STORAGE_DIR": str(Path(self.tmpdir.name) / "v2-store"),
        }
        with patch.dict(os.environ, env_patch, clear=False):
            os.environ.pop("EA_PROFILING_ENV_FILE", None)
            # 第1轮作答（60分，遗漏>=） -> v1
            g1 = {"id": self.grade1_id, "submission_id": self.sub1_id, "evaluation_id": self.eval1_id, "revision": 1, "supersedes_id": None, "org_id": 1, "course_id": 7, "student_id": 101, "created_at": datetime(2026, 12, 9, 10, 1, tzinfo=timezone.utc)}
            self.db.grade_revisions.append(g1)
            _run_coro(self.business.project_grade(self.db, self.actor, self.db.submissions[self.sub1_id], g1))
            v1 = _run_coro(self.business.learning_state(self.db, self.actor, 7, 101))
            self.state_validator.validate(v1)
            self.assertEqual(v1["version"], 1)
            self.assertIsNone(v1["previous_version_id"])
            self.assertEqual(v1["method_kind"], "research_prototype")
            self.assertEqual(v1["runtime_capability_status"], "verified")
            self.assertEqual(v1["research_status"], "current")
            self.assertEqual(v1["states"][self.kp_uuid]["state"], "bad")
            self.assertEqual(len(v1["exposed_issues"]), 1)
            self.assertEqual(v1["exposed_issues"][0]["submission_id"], self.sub1_id)

            # 重复投影同一 grade_revision（幂等验证）
            _run_coro(self.business.project_grade(self.db, self.actor, self.db.submissions[self.sub1_id], g1))
            self.assertEqual(len(self.db.profile_versions), 1)
            self.assertEqual(len(self.db.evidence_events), 1)

            # 第2轮作答（100分，修复边界） -> 增量生成 v2
            g2 = {"id": self.grade2_id, "submission_id": self.sub2_id, "evaluation_id": self.eval2_id, "revision": 1, "supersedes_id": None, "org_id": 1, "course_id": 7, "student_id": 101, "created_at": datetime(2026, 12, 9, 10, 2, tzinfo=timezone.utc)}
            self.db.grade_revisions.append(g2)
            _run_coro(self.business.project_grade(self.db, self.actor, self.db.submissions[self.sub2_id], g2))
            v2 = _run_coro(self.business.learning_state(self.db, self.actor, 7, 101))
            self.state_validator.validate(v2)
            self.assertEqual(v2["version"], 2)
            self.assertEqual(v2["previous_version_id"], v1["profile_version_id"])
            self.assertEqual(v2["states"][self.kp_uuid]["state"], "conflict")
            self.assertEqual(v2["concept_summaries"]["java.condition"]["counts"], {"Bad": 1, "Good": 1})
            self.assertEqual(len(v2["observations"]), 2)

            # 无 evidence.read 权限时必须脱敏（绝不泄露具体作答问题正文和观察列表）
            self.allow_evidence_read = False
            v2_restricted = _run_coro(self.business.learning_state(self.db, self.actor, 7, 101))
            self.state_validator.validate(v2_restricted)
            self.assertEqual(v2_restricted["observations"], [])
            self.assertEqual(v2_restricted["exposed_issues"], [])
            self.allow_evidence_read = True

            # 教师改分订正第1轮成绩为 100/100（revision=2） -> 触发洁净重建 v3，旧 Bad 观察彻底清除
            g1_rev2 = {"id": self.grade1_rev2_id, "submission_id": self.sub1_id, "evaluation_id": self.eval1_rev2_id, "revision": 2, "supersedes_id": self.grade1_id, "org_id": 1, "course_id": 7, "student_id": 101, "created_at": datetime(2026, 12, 9, 10, 3, tzinfo=timezone.utc)}
            self.db.grade_revisions.append(g1_rev2)
            _run_coro(self.business.project_grade(self.db, self.actor, self.db.submissions[self.sub1_id], g1_rev2))
            v3 = _run_coro(self.business.learning_state(self.db, self.actor, 7, 101))
            self.state_validator.validate(v3)
            self.assertEqual(v3["version"], 3)
            self.assertEqual(v3["previous_version_id"], v2["profile_version_id"])
            self.assertEqual(v3["trigger_type"], "grade_corrected")
            self.assertEqual(v3["states"][self.kp_uuid]["state"], "good")
            self.assertEqual(v3["concept_summaries"]["java.condition"]["counts"], {"Good": 2})
            self.assertEqual(v3["exposed_issues"], [])


if __name__ == "__main__":
    unittest.main()
