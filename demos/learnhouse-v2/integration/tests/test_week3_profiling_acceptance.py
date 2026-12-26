"""第三周动态学生画像与教材新知识点接入全场景自测套件。

严格遵循《教育智能体第三周详细任务》约定：
- 仅在测试数据中定义稳定的知识点测试编号与名称映射表（业务代码零硬编码）；
- 覆盖 20 分制 4 题初测（2+4+4+10，第 4 题 -20 ℃ 边界占 4 分）与甲、乙、丙三名虚拟学生两轮对照；
- 覆盖教材确认新知识点（未答=unknown）、未确认候选项排除、已提交未批阅（待批阅不按 0 分计）；
- 覆盖知识点改名与别名合并（“逻辑或”+“或运算”）：历史记录完整查回且不增加作答次数；
- 覆盖仅有错误选项无解释/无教师确认 -> 保留“错因待确认”；
- 覆盖四类复核改判与证据不足场景（10/10 改善 -> 6/10 复现 -> 同分 6/10 错因改为输出格式 -> 未评分/未考查原问题）；
- 覆盖情绪与学习动机独立展示（未填未知、不从失分推断、不因自报改变知识掌握结论）；
- 覆盖 OpenAPI LearningStateView Schema 校验与下游 recommendation_input 冻结快照兼容。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

TESTS_DIR = Path(__file__).resolve().parent
INTEGRATION_DIR = TESTS_DIR.parent
REPO_ROOT = INTEGRATION_DIR.parents[2]
API_DIR = REPO_ROOT / "demos" / "learnhouse-v2" / "upstream" / "learnhouse" / "apps" / "api"
for p in (str(REPO_ROOT), str(INTEGRATION_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import recommendation_input as ri
from test_profiling_runner import _DummyDB, _load_business_module, _run_coro


# === 测试专用知识点稳定编号与名称映射表（不写死在业务代码中；联调时替换为正式编号） ===
WEEK3_TEST_KP_MAP = {
    "ch5.relational_expr": "关系表达式",
    "ch5.logical_or": "逻辑或",
    "ch5.or_op_alias": "或运算",
    "ch5.branch_order": "分支判断顺序",
    "ch5.conditional_branch": "温度分档覆盖",
    "ch5.short_circuit_new": "短路求值（教材新确认）",
    "ch5.unconfirmed_cand": "待审核候选知识点",
}


def _initial_4q_content(kp_rel: str, kp_or: str, kp_order: str, kp_cond: str) -> dict:
    """统一 20 分制四题初测（单选2 + 判断4 + 简答4 + 编程10，其中第4题 -20℃ 边界占4分）。"""
    return {
        "title": "第 5 章 条件与逻辑初测（20 分）",
        "difficulty": "standard",
        "resource_purpose": "practice",
        "knowledge_point_ids": [kp_rel, kp_or, kp_order, kp_cond],
        "questions": [
            {
                "item_id": "q1",
                "type": "single_choice",
                "prompt": "已知 int a = 5, b = 5; 表达式 (a >= b) 的结果是？",
                "choices": [
                    {"key": "A", "label": "true"},
                    {"key": "B", "label": "false"},
                    {"key": "C", "label": "0"},
                    {"key": "D", "label": "编译错误"},
                ],
                "maximum_score": 2,
                "knowledge_point_ids": [kp_rel],
            },
            {
                "item_id": "q2",
                "type": "boolean",
                "prompt": "判断：当两个条件中只有一个成立时，逻辑“或”（||）表达式的结果为 true。",
                "maximum_score": 4,
                "knowledge_point_ids": [kp_or],
            },
            {
                "item_id": "q3",
                "type": "short_answer",
                "prompt": "简述 if - else if - else 多分支语句的执行顺序。",
                "maximum_score": 4,
                "knowledge_point_ids": [kp_order],
            },
            {
                "item_id": "q4",
                "type": "code_text",
                "language": "java",
                "prompt": "编写温度分档程序：当温度 t 小于等于 -20（明确恰好为 -20 ℃ 时属于严寒档）输出 EXTREME_COLD，否则输出 NORMAL。",
                "maximum_score": 10,
                "knowledge_point_ids": [kp_cond],
            },
        ],
    }


def _initial_4q_restricted() -> dict:
    return {
        "answers": [
            {"item_id": "q1", "value": "A", "rationale": "5 >= 5 为真"},
            {"item_id": "q2", "value": True, "rationale": "逻辑或只要有一个条件成立即为 true"},
            {"item_id": "q3", "value": "按从上到下顺序依次判断条件，命中首个为真的分支后执行并跳过其余分支"},
            {"item_id": "q4", "value": 'if (t <= -20) System.out.println("EXTREME_COLD"); else System.out.println("NORMAL");'},
        ]
    }


class ObjectiveFeedbackTests(unittest.TestCase):
    def test_only_explicit_concept_feedback_confirms_a_misconception(self):
        from profiling.mixed_analyzer import FixtureMixedProfilingClient
        client = FixtureMixedProfilingClient()
        for qtype in ('boolean', 'single_choice', 'multiple_choice'):
            for note in ('', '判断错误', '错因待确认，请复习逻辑或', '没有证据表明存在概念混淆',
                         '概念核对：逻辑或', '概念错误：请复习逻辑或', '概念错误：未发现',
                         '不是概念混淆', '概念错误：无', '请避免混淆逻辑与和逻辑或', '是否混淆了逻辑或？'):
                with self.subTest(qtype=qtype, note=note):
                    item = dict(item_id='q2', question_type=qtype, student_answer='false',
                                item_score=0, item_maximum_score=4, teacher_item_feedback=note)
                    result = client._classify_item(item, '整卷有概念混淆', 16, 20)
                    self.assertEqual(result[:3], ('Unknown', 'insufficient_evidence', 'insufficient_evidence'))
                    self.assertIn('错因待确认', result[3])
            for note in ('把逻辑或当成了逻辑与', '没有理解逻辑或的含义', '教师核实学生认为两个条件必须同时成立'):
                item['teacher_item_feedback'] = note
                self.assertEqual(client._classify_item(item, '', 16, 20)[2], 'concept_misconception')

    def test_model_cannot_override_a_negative_teacher_comment(self):
        from profiling.mixed_analyzer import MixedQuestionItem, MixedSubmissionEvidence, MixedSubmissionAnalyzer
        question = MixedQuestionItem('q2', 'boolean', '逻辑或', 4, ('logic',), ('point',),
                                     student_answer=False, item_score=0, teacher_feedback='没有证据表明存在概念混淆')
        evidence = MixedSubmissionEvidence(
            default_evidence_id='e', evidence_ids_by_concept={}, submission_id='s', grade_revision_id='g',
            binding_id='b', problem_title='初测', resource_purpose='practice', total_score=0,
            maximum_score=4, overall_feedback='', grade_reason='', judgment_source='teacher',
            observed_at='2026-12-26T00:00:00Z', provenance='demo', grade_revision=1, attempt_no=1,
            draft_saves=1, items=(question,))
        def overconfident(*args):
            return dict(item_diagnostics=[dict(item_id='q2', concept_id='logic', status='Bad',
                        error_category='knowledge_misunderstanding', error_subtype='concept_misconception',
                        description='混淆概念', evidence_quote='混淆概念')])
        diagnostic, = MixedSubmissionAnalyzer({'logic': '逻辑或'}, overconfident,
                                               model_id='fixture').analyze_submission(evidence)
        self.assertEqual(diagnostic['status'], 'Unknown')
        self.assertEqual(diagnostic['error_subtype'], 'insufficient_evidence')
        self.assertIn('错因待确认', diagnostic['description'])

    def test_alias_does_not_absorb_a_different_formal_point_by_name(self):
        from knowledge_point_resolver import resolve_course_knowledge_points
        catalog = resolve_course_knowledge_points([
            dict(id='1', code='a', label='逻辑或', textbook_aliases=['或运算']),
            dict(id='2', code='b', label='或运算', definition={'aliases': ['逻辑或']}),
            dict(id='3', code='c', label='候选', definition={'confirmed': False}),
        ])
        self.assertEqual(catalog.canonical_code_to_id, {'a': '1', 'b': '2'})
        self.assertEqual(catalog.canonical_kps[0]['aliases'], ['或运算'])


class Week3ProfilingAcceptanceTests(unittest.TestCase):
    """第三周动态学生画像全场景自测。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.storage_root = Path(self.tmpdir.name) / "profiles"
        self.input_store = Path(self.tmpdir.name) / "inputs"

        self.kp_rel = str(uuid4())
        self.kp_or = str(uuid4())
        self.kp_or_alias = str(uuid4())
        self.kp_order = str(uuid4())
        self.kp_cond = str(uuid4())
        self.kp_new_unattempted = str(uuid4())
        self.kp_candidate = str(uuid4())

        self.b_init = str(uuid4())
        self.b_follow_jia = str(uuid4())
        self.b_follow_yi = str(uuid4())
        self.b_follow_bing = str(uuid4())
        self.b_alias_r1 = str(uuid4())
        self.b_alias_r2 = str(uuid4())
        self.b_uncertain = str(uuid4())

        self.db = _DummyDB(self.kp_cond, self.b_init, self.b_follow_yi)
        self.db.kps = [
            {"id": self.kp_rel, "code": "ch5.relational_expr", "label": "关系表达式", "version": "w3", "definition": {"confirmed": True}},
            {"id": self.kp_or, "code": "ch5.logical_or", "label": "逻辑或", "version": "w3", "definition": {"confirmed": True}},
            {"id": self.kp_order, "code": "ch5.branch_order", "label": "分支判断顺序", "version": 1, "definition": {"confirmed": True}},
            {"id": self.kp_cond, "code": "ch5.conditional_branch", "label": "温度分档覆盖", "version": "w3", "definition": {"confirmed": True}},
            {"id": self.kp_new_unattempted, "code": "ch5.short_circuit_new", "label": "短路求值（教材新确认）", "version": "w3", "definition": {"confirmed": True}},
            {"id": self.kp_candidate, "code": "ch5.unconfirmed_cand", "label": "待审核候选知识点", "version": "w3", "definition": {"status": "candidate", "confirmed": False}},
        ]
        self.db.bindings.update({
            self.b_init: {"id": self.b_init, "title": "第 5 章初测（20分）"},
            self.b_follow_jia: {"id": self.b_follow_jia, "title": "生活场景逻辑或专项补练"},
            self.b_follow_yi: {"id": self.b_follow_yi, "title": "分段计费临界值专项补练"},
            self.b_follow_bing: {"id": self.b_follow_bing, "title": "机器人充电调度进阶练习"},
            self.b_alias_r1: {"id": self.b_alias_r1, "title": "或运算历史练习"},
            self.b_alias_r2: {"id": self.b_alias_r2, "title": "逻辑或巩固练习"},
            self.b_uncertain: {"id": self.b_uncertain, "title": "仅客观选项无评语测验"},
        })

        self.rv_init = str(uuid4())
        self.db.resource_versions[self.rv_init] = {
            "id": self.rv_init,
            "content": _initial_4q_content(self.kp_rel, self.kp_or, self.kp_order, self.kp_cond),
            "restricted_content": _initial_4q_restricted(),
            "knowledge_point_ids": [self.kp_rel, self.kp_or, self.kp_order, self.kp_cond],
            "source_manifest": {"difficulty": "standard", "resource_purpose": "practice"},
        }

        self.business, self.HTTPException = _load_business_module(lambda: True)
        # 注入轻量级 learning_progress 与 recommendation_import stub，保留真实 practice_outcome.py！
        # 不污染同一进程内后续使用真实 FastAPI 路由的数据库测试。
        src_mod = types.ModuleType("src")
        edu_mod = types.ModuleType("src.education")
        self.enterContext(patch.dict(sys.modules, {"src": src_mod, "src.education": edu_mod}))
        lp_mod = types.ModuleType("src.education.learning_progress")

        async def _lp(*args, **kwargs):
            return []

        async def _vg(db, actor, course_id, student_id, *args, **kwargs):
            return {str(g["id"]) for g in db._effective_grades(actor.org_id, course_id, student_id)}

        lp_mod.learning_progress = _lp
        lp_mod.visible_grade_ids = _vg

        ri_mod = types.ModuleType("src.education.recommendation_import")

        async def _tt(*args, **kwargs):
            return None

        ri_mod.teacher_trace = _tt

        # 加载真实的 practice_outcome.py 模块以端到端验证四类改判逻辑
        from importlib.util import module_from_spec, spec_from_file_location
        po_spec = spec_from_file_location("src.education.practice_outcome", API_DIR / "src" / "education" / "practice_outcome.py")
        po_mod = module_from_spec(po_spec)
        po_spec.loader.exec_module(po_mod)

        sys.modules["src.education.learning_progress"] = lp_mod
        sys.modules["src.education.recommendation_import"] = ri_mod
        sys.modules["src.education.practice_outcome"] = po_mod
        setattr(src_mod, "education", edu_mod)
        setattr(edu_mod, "learning_progress", lp_mod)
        setattr(edu_mod, "recommendation_import", ri_mod)
        setattr(edu_mod, "practice_outcome", po_mod)

        # 扩展 _DummyDB 的 stats 查询以返回 practice_outcome 所需的 outcome_scores / personal_practice / submission_id / submitted_at
        orig_execute = self.db.execute

        async def _enhanced_execute(stmt, params=None):
            sql = str(stmt)
            p = dict(params or {})
            if "FROM ea.grade_revision g JOIN ea.evaluation e" in sql and "outcome_scores" in sql:
                eff = self.db._effective_grades(p["org"], p["course"], p["student"])
                out = []
                for g in eff:
                    ev = self.db.evaluations[str(g["evaluation_id"])]
                    sub = self.db.submissions[str(g["submission_id"])]
                    bnd = self.db.bindings.get(str(sub.get("binding_id")), {})
                    out.append({
                        "id": g["id"],
                        "score": ev["score"],
                        "maximum_score": ev["maximum_score"],
                        "source": ev["source"],
                        "submission_id": sub["id"],
                        "submitted_at": sub["accepted_at"],
                        "provenance": sub.get("provenance", "demo"),
                        "outcome_scores": (ev.get("details") or {}).get("item_scores") or [],
                        "personal_practice": (bnd.get("rules_snapshot") or {}).get("personal_practice"),
                    })
                out.sort(key=lambda r: (r["submitted_at"], str(r["submission_id"])), reverse=True)
                from test_profiling_runner import _MappingResult
                return _MappingResult(out)
            return await orig_execute(stmt, params)

        self.db.execute = _enhanced_execute

        self.teacher = SimpleNamespace(org_id=1, user_id=9, role="teacher", principal_id=str(uuid4()), service_id=str(uuid4()))
        self.env = {
            "EA_PROFILING_FIXTURE_COURSE_ID": "7",
            "EA_PROFILING_STORAGE_DIR": str(self.storage_root),
            "EA_RECOMMENDATION_INPUT_STORE": str(self.input_store),
        }

    def tearDown(self):
        self.tmpdir.cleanup()

    def _submit(
        self,
        *,
        student_id: int,
        rv_id: str,
        binding_id: str,
        answers: list[dict],
        draft_revision: int = 1,
        submission_id: str | None = None,
    ) -> dict:
        sub_id = submission_id or str(uuid4())
        att_id = str(uuid4())
        now = self.db._next_ts()
        self.db.attempts[att_id] = {"attempt_no": 1, "draft_revision": draft_revision}
        sub = {
            "id": sub_id,
            "org_id": 1,
            "course_id": 7,
            "student_id": student_id,
            "attempt_id": att_id,
            "binding_id": binding_id,
            "resource_version_id": rv_id,
            "rubric_version_id": None,
            "answer_snapshot": {"answers": answers},
            "provenance": "demo",
            "accepted_at": now,
        }
        self.db.submissions[sub_id] = sub
        return sub

    def _grade(
        self,
        sub: dict,
        *,
        score: float,
        max_score: float,
        item_scores: list[dict],
        overall_feedback: str,
        revision: int = 1,
        supersedes_id: str | None = None,
    ) -> dict:
        eval_id = str(uuid4())
        grade_id = str(uuid4())
        now = self.db._next_ts()
        self.db.evaluations[eval_id] = {
            "id": eval_id,
            "submission_id": sub["id"],
            "source": "teacher",
            "outcome": "scored",
            "score": score,
            "maximum_score": max_score,
            "feedback": {"text": overall_feedback},
            "details": {"item_scores": item_scores},
        }
        grade = {
            "id": grade_id,
            "org_id": 1,
            "course_id": 7,
            "submission_id": sub["id"],
            "student_id": sub["student_id"],
            "evaluation_id": eval_id,
            "revision": revision,
            "supersedes_id": supersedes_id,
            "reason": "首轮批阅" if revision == 1 else "教师复核改判",
            "effective_at": now,
            "created_at": now,
        }
        self.db.grade_revisions.append(grade)
        _run_coro(self.business.project_grade(self.db, self.teacher, sub, grade))
        return grade

    def test_three_students_20pt_two_rounds_and_unattempted_kps(self):
        """验收甲/乙/丙 20 分制初测、补练分化、新确认未答知识点=unknown 及未确认候选项排除。"""
        with patch.dict(os.environ, self.env, clear=False):
            # 1) 学生甲（uid=201）：2、0、4、10 = 16/20，把逻辑“或”当成了“与”
            sub_jia1 = self._submit(
                student_id=201, rv_id=self.rv_init, binding_id=self.b_init,
                answers=[
                    {"item_id": "q1", "value": "A"},
                    {"item_id": "q2", "value": False},
                    {"item_id": "q3", "value": "自上而下依次判断，首个条件成立即执行"},
                    {"item_id": "q4", "value": 'if (t <= -20) System.out.println("EXTREME_COLD"); else System.out.println("NORMAL");'},
                ],
            )
            g_jia1 = self._grade(
                sub_jia1, score=16, max_score=20,
                item_scores=[
                    {"item_id": "q1", "score": 2, "maximum_score": 2, "feedback": "正确"},
                    {"item_id": "q2", "score": 0, "maximum_score": 4, "feedback": "教师核实甲认为两个条件必须同时成立，把逻辑或当成了逻辑与"},
                    {"item_id": "q3", "score": 4, "maximum_score": 4, "feedback": "完整清晰"},
                    {"item_id": "q4", "score": 10, "maximum_score": 10, "feedback": "边界与分支正确"},
                ],
                overall_feedback="逻辑或概念需巩固",
            )
            # 甲补练：换生活场景逻辑“或”判断题并答对
            rv_jia2 = str(uuid4())
            self.db.resource_versions[rv_jia2] = {
                "id": rv_jia2,
                "content": {
                    "title": "生活场景逻辑或专项补练",
                    "knowledge_point_ids": [self.kp_or],
                    "questions": [{
                        "item_id": "p1", "type": "boolean",
                        "prompt": "某景区免票规则为“年龄小于6岁或身高低于1.2米”。若某儿童5岁、身高1.25米，则满足免票条件。",
                        "maximum_score": 4, "knowledge_point_ids": [self.kp_or],
                    }],
                },
                "restricted_content": {"answers": [{"item_id": "p1", "value": True}]},
                "knowledge_point_ids": [self.kp_or],
                "source_manifest": {"difficulty": "basic", "resource_purpose": "practice"},
            }
            self.db.bindings[self.b_follow_jia]["rules_snapshot"] = {
                "personal_practice": {
                    "title": "生活场景逻辑或专项补练",
                    "knowledge_point_id": self.kp_or,
                    "concept_id": "ch5.logical_or",
                    "item_id": "p1",
                    "strategy": "targeted",
                    "matched_errors": ["concept_misconception"],
                    "origin_issues": [{
                        "submission_id": sub_jia1["id"], "item_id": "q2", "grade_revision_id": g_jia1["id"],
                        "knowledge_point_id": self.kp_or, "concept_code": "ch5.logical_or",
                        "error_subtype": "concept_misconception",
                    }],
                }
            }
            sub_jia2 = self._submit(student_id=201, rv_id=rv_jia2, binding_id=self.b_follow_jia, answers=[{"item_id": "p1", "value": True}])
            self._grade(sub_jia2, score=4, max_score=4, item_scores=[{"item_id": "p1", "score": 4, "maximum_score": 4, "feedback": "已理解逻辑或只需一个条件成立"}], overall_feedback="换题后答对")

            st_jia = _run_coro(self.business.learning_state(self.db, self.teacher, 7, 201))
            self.assertEqual(st_jia["practice_outcomes"][0]["status"], "improved")
            self.assertIn("本次有改善", st_jia["practice_outcomes"][0]["summary"])
            # 新确认未作答知识点保留 unknown，未确认候选项不出现在 states / catalog 中
            self.assertEqual(st_jia["states"][self.kp_new_unattempted]["state"], "unknown")
            self.assertEqual(st_jia["states"][self.kp_new_unattempted]["evidence_ids"], [])
            self.assertNotIn(self.kp_candidate, st_jia["states"])
            self.assertFalse(any(k["id"] == self.kp_candidate for k in st_jia["knowledge_point_catalog"]))
            # 两轮长期表现保持 pending_observation
            self.assertEqual(st_jia["profile_dimensions"]["long_term_performance"]["long_term_status"], "pending_observation")
            self.assertIn("待观察", st_jia["profile_dimensions"]["long_term_performance"]["summary_text"])

            # 2) 学生丙（uid=203）：2、4、4、10 = 20/20，基础全对，首次尝试进阶题“机器人充电调度”
            sub_bing1 = self._submit(
                student_id=203, rv_id=self.rv_init, binding_id=self.b_init,
                answers=[
                    {"item_id": "q1", "value": "A"},
                    {"item_id": "q2", "value": True},
                    {"item_id": "q3", "value": "按从上到下顺序依次判断条件，命中首个为真的分支后跳过后续分支"},
                    {"item_id": "q4", "value": 'if (t <= -20) System.out.println("EXTREME_COLD"); else System.out.println("NORMAL");'},
                ],
            )
            self._grade(
                sub_bing1, score=20, max_score=20,
                item_scores=[
                    {"item_id": "q1", "score": 2, "maximum_score": 2, "feedback": "正确"},
                    {"item_id": "q2", "score": 4, "maximum_score": 4, "feedback": "正确"},
                    {"item_id": "q3", "score": 4, "maximum_score": 4, "feedback": "正确"},
                    {"item_id": "q4", "score": 10, "maximum_score": 10, "feedback": "完全正确"},
                ],
                overall_feedback="基础题全对",
            )
            rv_bing2 = str(uuid4())
            self.db.resource_versions[rv_bing2] = {
                "id": rv_bing2,
                "content": {
                    "title": "机器人充电调度进阶题",
                    "knowledge_point_ids": [self.kp_cond],
                    "questions": [{
                        "item_id": "e1", "type": "code_text", "language": "java",
                        "prompt": "机器人电量 <= 15 且非紧急任务则进入充电，否则继续执行。",
                        "maximum_score": 10, "knowledge_point_ids": [self.kp_cond],
                    }],
                },
                "restricted_content": {"answers": [{"item_id": "e1", "value": "if (bat <= 15 && !urgent) charge();"}]},
                "knowledge_point_ids": [self.kp_cond],
                "source_manifest": {"difficulty": "challenge", "resource_purpose": "practice"},
            }
            self.db.bindings[self.b_follow_bing]["rules_snapshot"] = {
                "personal_practice": {
                    "title": "机器人充电调度进阶题",
                    "knowledge_point_id": self.kp_cond,
                    "concept_id": "ch5.conditional_branch",
                    "item_id": "e1",
                    "strategy": "extension",
                    "matched_errors": [],
                    "origin_issues": [],
                }
            }
            sub_bing2 = self._submit(student_id=203, rv_id=rv_bing2, binding_id=self.b_follow_bing, answers=[{"item_id": "e1", "value": "if (bat <= 15 && !urgent) charge();"}])
            self._grade(sub_bing2, score=10, max_score=10, item_scores=[{"item_id": "e1", "score": 10, "maximum_score": 10, "feedback": "进阶题正确"}], overall_feedback="表现稳定")
            st_bing = _run_coro(self.business.learning_state(self.db, self.teacher, 7, 203))
            self.assertEqual(st_bing["exposed_issues"], [])
            self.assertEqual(
                st_bing["profile_dimensions"]["knowledge_mastery"]["concepts"]["ch5.conditional_branch"]["mastery_tier"],
                "stable_basic",
            )
            self.assertEqual(st_bing["practice_outcomes"][0]["status"], "no_baseline")

    def test_yi_four_regrade_and_evidence_insufficiency_scenarios_plus_independent_affect(self):
        """验收学生乙：四类复核改判/证据不足场景、待批阅不计0分、情绪动机不改掌握结论与 OpenAPI 校验。"""
        with patch.dict(os.environ, self.env, clear=False):
            # 乙（uid=202）初测：2、4、4、6 = 16/20，第 4 题漏掉 -20 ℃ 等号
            sub_yi1 = self._submit(
                student_id=202, rv_id=self.rv_init, binding_id=self.b_init,
                answers=[
                    {"item_id": "q1", "value": "A"},
                    {"item_id": "q2", "value": True},
                    {"item_id": "q3", "value": "自上而下依次判断，首个条件成立即执行"},
                    {"item_id": "q4", "value": 'if (t < -20) System.out.println("EXTREME_COLD"); else System.out.println("NORMAL");'},
                ],
                draft_revision=2,
            )
            g_yi1 = self._grade(
                sub_yi1, score=16, max_score=20,
                item_scores=[
                    {"item_id": "q1", "score": 2, "maximum_score": 2, "feedback": "正确"},
                    {"item_id": "q2", "score": 4, "maximum_score": 4, "feedback": "正确"},
                    {"item_id": "q3", "score": 4, "maximum_score": 4, "feedback": "正确"},
                    {"item_id": "q4", "score": 6, "maximum_score": 10, "feedback": "边界遗漏：-20 ℃ 遗漏等号"},
                ],
                overall_feedback="编程题漏掉 -20 边界等号",
            )

            # 准备乙的分段计费补练题
            rv_yi2 = str(uuid4())
            self.db.resource_versions[rv_yi2] = {
                "id": rv_yi2,
                "content": {
                    "title": "按重量分段计费专项补练",
                    "knowledge_point_ids": [self.kp_cond],
                    "questions": [{
                        "item_id": "f1", "type": "code_text", "language": "java",
                        "prompt": "按重量 w 分段计费：重量不超过 10 kg（<= 10）收费 15 元，否则 30 元。",
                        "maximum_score": 10, "knowledge_point_ids": [self.kp_cond],
                    }],
                },
                "restricted_content": {"answers": [{"item_id": "f1", "value": "if (w <= 10) fee = 15; else fee = 30;"}]},
                "knowledge_point_ids": [self.kp_cond],
                "source_manifest": {"difficulty": "standard", "resource_purpose": "practice"},
            }
            self.db.bindings[self.b_follow_yi]["rules_snapshot"] = {
                "personal_practice": {
                    "title": "按重量分段计费专项补练",
                    "knowledge_point_id": self.kp_cond,
                    "concept_id": "ch5.conditional_branch",
                    "item_id": "f1",
                    "strategy": "targeted",
                    "matched_errors": ["boundary_omission"],
                    "origin_issues": [{
                        "submission_id": sub_yi1["id"], "item_id": "q4", "grade_revision_id": g_yi1["id"],
                        "knowledge_point_id": self.kp_cond, "concept_code": "ch5.conditional_branch",
                        "error_subtype": "boundary_omission",
                    }],
                }
            }

            # 场景 4d-1：乙提交补练但尚未评分 -> 待批阅不按 0 分计，不判断改善
            sub_yi2 = self._submit(
                student_id=202, rv_id=rv_yi2, binding_id=self.b_follow_yi,
                answers=[{"item_id": "f1", "value": "if (w < 10) fee = 15; else fee = 30;"}],
            )
            st_pending = _run_coro(self.business.learning_state(self.db, self.teacher, 7, 202))
            self.assertEqual(len(st_pending["pending_submissions"]), 1)
            self.assertEqual(st_pending["pending_submissions"][0]["status"], "pending_grading")
            self.assertEqual(st_pending["practice_outcomes"][0]["status"], "inconclusive")
            self.assertIn("尚未评分", st_pending["practice_outcomes"][0]["summary"])
            self.assertEqual(st_pending["statistics"]["effective_results"], 1)  # 未批阅不计入 0 分成绩

            # 场景 4a：补练初评 10/10，教师确认边界处理正确 -> 显示“本次有改善”
            g_yi2_r1 = self._grade(
                sub_yi2, score=10, max_score=10,
                item_scores=[{"item_id": "f1", "score": 10, "maximum_score": 10, "feedback": "教师确认边界处理正确"}],
                overall_feedback="本次边界处理正确",
            )
            st_4a = _run_coro(self.business.learning_state(self.db, self.teacher, 7, 202))
            self.assertEqual(st_4a["practice_outcomes"][0]["status"], "improved")
            self.assertIn("本次有改善", st_4a["practice_outcomes"][0]["summary"])
            self.assertEqual(st_4a["profile_dimensions"]["learning_behavior"]["submission_count"], 2)

            # 场景 4b：复核后改为 6/10，确认仍遗漏等号 -> 更新为“同类问题仍在”，提交次数仍为 2（重批未增次数）
            g_yi2_r2 = self._grade(
                sub_yi2, score=6, max_score=10,
                item_scores=[{"item_id": "f1", "score": 6, "maximum_score": 10, "feedback": "复核确认仍遗漏等号，w == 10 未覆盖"}],
                overall_feedback="复核改判：仍遗漏等号",
                revision=2, supersedes_id=g_yi2_r1["id"],
            )
            st_4b = _run_coro(self.business.learning_state(self.db, self.teacher, 7, 202))
            self.assertEqual(st_4b["trigger_type"], "grade_corrected")
            self.assertEqual(st_4b["practice_outcomes"][0]["status"], "recurring")
            self.assertIn("同类问题仍在", st_4b["practice_outcomes"][0]["summary"])
            self.assertIn("before", st_4b["practice_outcomes"][0])
            self.assertIn("after", st_4b["practice_outcomes"][0])
            self.assertEqual(st_4b["profile_dimensions"]["learning_behavior"]["submission_count"], 2)
            self.assertIn("未增加提交次数", st_4b["profile_dimensions"]["learning_behavior"]["summary_text"])

            # 场景 4c：分数不变（仍 6/10），错因更正为“仅有输出格式问题” -> 重新核对原问题，不能继续断言漏等号
            self._grade(
                sub_yi2, score=6, max_score=10,
                item_scores=[{"item_id": "f1", "score": 6, "maximum_score": 10, "feedback": "复核更正：仅有输出格式空格问题，逻辑无误"}],
                overall_feedback="同分改判：仅输出格式问题",
                revision=3, supersedes_id=g_yi2_r2["id"],
            )
            st_4c = _run_coro(self.business.learning_state(self.db, self.teacher, 7, 202))
            latest_f1_issues = [i for i in st_4c["exposed_issues"] if i.get("item_id") == "f1"]
            self.assertEqual(len(latest_f1_issues), 1)
            self.assertEqual(latest_f1_issues[0]["error_subtype"], "output_format_error")
            self.assertNotEqual(st_4c["practice_outcomes"][0]["status"], "recurring")
            self.assertEqual(st_4c["practice_outcomes"][0]["status"], "inconclusive")
            self.assertIn("输出格式", st_4c["practice_outcomes"][0]["summary"])

            # 场景 4d-2：补练题未考查原问题（matched_errors 不含 boundary_omission）-> 不判断已经改善
            self.db.bindings[self.b_follow_yi]["rules_snapshot"]["personal_practice"]["matched_errors"] = ["output_format_error"]
            st_4d2 = _run_coro(self.business.learning_state(self.db, self.teacher, 7, 202))
            self.assertEqual(st_4d2["practice_outcomes"][0]["status"], "inconclusive")
            self.assertIn("未考查原问题", st_4d2["practice_outcomes"][0]["summary"])

            # 情绪与学习动机独立性验证：自报后掌握状态 states 与 knowledge_mastery 完全不被篡改
            self.assertEqual(st_4c["profile_dimensions"]["affect_and_motivation"]["status"], "unknown")
            states_before_sr = json.dumps(st_4c["states"], sort_keys=True)
            mastery_before_sr = json.dumps(st_4c["profile_dimensions"]["knowledge_mastery"], sort_keys=True)

            stu_yi_actor = SimpleNamespace(org_id=1, user_id=202, role="student", principal_id=str(uuid4()), service_id=str(uuid4()))
            _run_coro(self.business.record_self_report(
                self.db, stu_yi_actor, 7,
                {"emotion_state": "confident", "learning_goal": "fix_errors", "self_perceived_difficulty": "moderate", "note_text": "感觉自己会了"},
                event_key="yi-sr-1",
            ))
            st_after_sr = _run_coro(self.business.learning_state(self.db, self.teacher, 7, 202))
            self.assertEqual(st_after_sr["profile_dimensions"]["affect_and_motivation"]["status"], "observed")
            self.assertFalse(st_after_sr["profile_dimensions"]["affect_and_motivation"]["affects_mastery_judgment"])
            self.assertEqual(json.dumps(st_after_sr["states"], sort_keys=True), states_before_sr)
            self.assertEqual(json.dumps(st_after_sr["profile_dimensions"]["knowledge_mastery"], sort_keys=True), mastery_before_sr)

            # OpenAPI LearningStateView 严格校验
            from jsonschema import Draft202012Validator
            schema_doc = json.loads((API_DIR / "src" / "education" / "business_schema.json").read_text(encoding="utf-8"))
            schemas = schema_doc["components"]["schemas"]
            ls_schema = json.loads(json.dumps({"$defs": schemas, **schemas["LearningStateView"]}).replace("#/components/schemas/", "#/$defs/"))
            self.assertEqual(list(Draft202012Validator(ls_schema).iter_errors(st_after_sr)), [])
            self.assertEqual(list(Draft202012Validator(ls_schema).iter_errors(st_pending)), [])

    def test_alias_merge_rename_and_uncertain_objective_error(self):
        """验收“逻辑或”+“或运算”别名合并、正式知识点改名保留历史不增次数，以及仅有错误选项->错因待确认。"""
        with patch.dict(os.environ, self.env, clear=False):
            # 1) 仅有错误选项、没有解释和教师确认 -> 必须保留“错因待确认”（Unknown / insufficient_evidence）
            rv_unc = str(uuid4())
            self.db.resource_versions[rv_unc] = {
                "id": rv_unc,
                "content": {
                    "title": "仅客观选项测验",
                    "knowledge_point_ids": [self.kp_or],
                    "questions": [{
                        "item_id": "u1", "type": "boolean",
                        "prompt": "逻辑或只要有一个条件成立即返回 true。",
                        "maximum_score": 4, "knowledge_point_ids": [self.kp_or],
                    }],
                },
                "restricted_content": {"answers": [{"item_id": "u1", "value": True}]},
                "knowledge_point_ids": [self.kp_or],
                "source_manifest": {"difficulty": "basic", "resource_purpose": "practice"},
            }
            sub_u = self._submit(student_id=204, rv_id=rv_unc, binding_id=self.b_uncertain, answers=[{"item_id": "u1", "value": False}])
            self._grade(sub_u, score=0, max_score=4, item_scores=[{"item_id": "u1", "score": 0, "maximum_score": 4, "feedback": ""}], overall_feedback="")
            st_u = _run_coro(self.business.learning_state(self.db, self.teacher, 7, 204))
            self.assertEqual(st_u["exposed_issues"], [])  # 不得武断断言概念混淆为 Bad
            obs_u = st_u["observations"]
            self.assertEqual(len(obs_u), 1)
            self.assertEqual(obs_u[0]["status"], "Unknown")
            self.assertEqual(obs_u[0]["error_subtype"], "insufficient_evidence")
            self.assertIn("错因待确认", obs_u[0]["description"])
            self.assertEqual(st_u["profile_dimensions"]["error_patterns"]["by_category"]["insufficient_evidence"], 1)

            # 2) “逻辑或”与“或运算”别名合并 + 正式知识点改名：历史记录保留且作答次数不增加
            self.db.kps.append({
                "id": self.kp_or_alias,
                "code": "ch5.or_op_alias",
                "label": "或运算",
                "version": "w3",
                "definition": {"confirmed": True},
            })
            rv_alias = str(uuid4())
            self.db.resource_versions[rv_alias] = {
                "id": rv_alias,
                "content": {
                    "title": "或运算历史练习",
                    "knowledge_point_ids": [self.kp_or_alias],
                    "questions": [{
                        "item_id": "a1", "type": "boolean",
                        "prompt": "或运算中任一条件为真则结果为真。",
                        "maximum_score": 4, "knowledge_point_ids": [self.kp_or_alias],
                    }],
                },
                "restricted_content": {"answers": [{"item_id": "a1", "value": True}]},
                "knowledge_point_ids": [self.kp_or_alias],
                "source_manifest": {"difficulty": "basic", "resource_purpose": "practice"},
            }
            sub_a1 = self._submit(student_id=205, rv_id=rv_alias, binding_id=self.b_alias_r1, answers=[{"item_id": "a1", "value": False}])
            self._grade(sub_a1, score=0, max_score=4, item_scores=[{"item_id": "a1", "score": 0, "maximum_score": 4, "feedback": "概念混淆：把或运算当成了与运算"}], overall_feedback="需巩固或运算")

            # 教师执行别名合并（将“或运算”合并入“逻辑或”）并把正式知识点改名为“逻辑或运算”
            for kp in self.db.kps:
                if kp["id"] == self.kp_or:
                    kp["label"] = "逻辑或运算"
                    kp["definition"] = {"confirmed": True, "aliases": ["或运算"], "merged_from_ids": [self.kp_or_alias]}
                elif kp["id"] == self.kp_or_alias:
                    kp["definition"] = {"confirmed": True, "status": "merged", "merged_into_id": self.kp_or}

            # 仅改名与合并后（尚未做第 2 次题）直接查回历史：名称已更新、历史可查回、作答次数仍为 1
            st_merged_r1 = _run_coro(self.business.learning_state(self.db, self.teacher, 7, 205))
            self.assertIn(self.kp_or, st_merged_r1["states"])
            self.assertNotIn(self.kp_or_alias, st_merged_r1["states"])
            self.assertEqual(len(st_merged_r1["states"][self.kp_or]["evidence_ids"]), 1)
            self.assertEqual(st_merged_r1["profile_dimensions"]["learning_behavior"]["submission_count"], 1)
            or_meta = next(k for k in st_merged_r1["knowledge_point_catalog"] if k["id"] == self.kp_or)
            self.assertEqual(or_meta["label"], "逻辑或运算")
            self.assertIn("或运算", or_meta["aliases"])

            # 再用正式知识点“逻辑或运算”做第 2 次巩固练习并答对：两轮合并到同一正式知识点，提交次数准确为 2
            rv_canon = str(uuid4())
            self.db.resource_versions[rv_canon] = {
                "id": rv_canon,
                "content": {
                    "title": "逻辑或运算巩固练习",
                    "knowledge_point_ids": [self.kp_or],
                    "questions": [{
                        "item_id": "a2", "type": "boolean",
                        "prompt": "两个条件只有一个为真时，逻辑或结果为真。",
                        "maximum_score": 4, "knowledge_point_ids": [self.kp_or],
                    }],
                },
                "restricted_content": {"answers": [{"item_id": "a2", "value": True}]},
                "knowledge_point_ids": [self.kp_or],
                "source_manifest": {"difficulty": "basic", "resource_purpose": "practice"},
            }
            sub_a2 = self._submit(student_id=205, rv_id=rv_canon, binding_id=self.b_alias_r2, answers=[{"item_id": "a2", "value": True}])
            self._grade(sub_a2, score=4, max_score=4, item_scores=[{"item_id": "a2", "score": 4, "maximum_score": 4, "feedback": "正确掌握逻辑或"}], overall_feedback="进步明显")

            st_merged_r2 = _run_coro(self.business.learning_state(self.db, self.teacher, 7, 205))
            self.assertEqual(st_merged_r2["profile_dimensions"]["learning_behavior"]["submission_count"], 2)
            self.assertEqual(st_merged_r2["profile_dimensions"]["long_term_performance"]["overall_trend"], "improving")
            self.assertEqual(st_merged_r2["profile_dimensions"]["knowledge_mastery"]["concepts"]["ch5.logical_or"]["label"], "逻辑或运算")
            self.assertEqual(len(st_merged_r2["states"][self.kp_or]["evidence_ids"]), 2)

            # 下游推荐冻结快照可按正式知识点 code 直接加载校验
            pv_latest = [p for p in self.db.profile_versions if p["student_id"] == 205][-1]
            rec_in = pv_latest["research_fields"]["recommendation_input"]
            prof_snap = ri.load_frozen_json(self.input_store, rec_in["profile_sha256"])
            cat_snap = ri.load_frozen_json(self.input_store, rec_in["catalog_sha256"])
            frozen = ri.prepare_versioned_context(
                cat_snap, prof_snap, pv_latest,
                org_id=1, course_id=7, student_id=205,
                expected_profile_id=pv_latest["id"], expected_version=pv_latest["version"],
                allowed_concept_ids=["ch5.logical_or"],
            )
            self.assertIn("ch5.logical_or", frozen["context"]["concept_context"])


if __name__ == "__main__":
    unittest.main()
