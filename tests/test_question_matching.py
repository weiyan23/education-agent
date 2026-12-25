"""逐题筛选与去重，无需数据库。"""
import unittest
from copy import deepcopy

from recommendation.question_matching import match_questions, question_key
from recommendation.practice_strategy import build_practice_needs


def question(item="q1", prompt="判断 x >= 5", **changes):
    return dict(item_id=item, prompt=prompt, type="boolean", knowledge_point_ids=["kp"]) | changes


def resource(*questions, version="v1"):
    return dict(binding_id="b", binding_version=1, recipient_id="r", resource_version_id=version,
                publication_event_id="pub", difficulty="foundation", knowledge_point_ids={"branch": "kp"},
                questions=list(questions))


class QuestionMatchingTests(unittest.TestCase):
    def setUp(self):
        self.need = dict(concept_id="branch", strategy="foundation", preferred_difficulty="foundation",
                         preferred_types=["boolean", "single_choice"])

    def test_mixed_resource(self):
        r = resource(question(), question("q2", "编程", type="code_text"),
                     question("q3", "循环", knowledge_point_ids=["other"]),
                     question("q4", "综合题", difficulty="challenge"),
                     question("q5", "选择", type="single_choice", choices=[{"key":"A","label":"正确"}]))
        original = deepcopy(r)
        result = match_questions(self.need, [r], set())
        self.assertEqual([q["item_id"] for q in result], ["q1", "q5"])
        self.assertNotIn("prompt", result[0])
        self.assertEqual(r, original)

    def test_cross_version_and_changed_numbers(self):
        resources = [resource(question()), resource(question("copy", " 判断  x >= 10 "), version="v2")]
        self.assertEqual(len(match_questions(self.need, resources, set())), 1)
        self.assertEqual(match_questions(self.need, resources, {question_key(question())}), [])

    def test_same_id_different_tasks(self):
        resources = [resource(question()), resource(question(prompt="判断 x > 5"), version="v2")]
        self.assertEqual(len(match_questions(self.need, resources, set())), 2)

    def test_threshold_scene_and_person_rewrites_preserve_logic(self):
        def key(text):
            return question_key(question(prompt=text))
        self.assertEqual(key('场馆满20人或下雨时关闭。'), key('公园满30人或下雨时关闭。'))
        self.assertNotEqual(key('场馆未满20人或下雨时关闭。'), key('公园满20人或下雨时关闭。'))
        self.assertEqual(key('李同学持卡，李同学可以入场吗？'), key('陈同学持卡，陈同学可以入场吗？'))
        self.assertNotEqual(key('小陈持卡，小王能否入场？'), key('小王持卡，小王能否入场？'))

    def test_choice_order(self):
        choices = [{"label":"对"}, {"label":"错"}]
        self.assertEqual(question_key(question(choices=choices)),
                         question_key(question(choices=choices[::-1])))

    def test_ambiguous_or_missing_fields(self):
        r = resource(question(), question(), question("q2", type="unknown"), question("q3", ""))
        self.assertEqual(match_questions(self.need, [r], set()), [])

    def test_missing_level(self):
        r = resource(question())
        del r["difficulty"]
        self.assertEqual(match_questions(self.need, [r], set()), [])
        self.need.update(strategy="diagnostic", preferred_types=[], preferred_difficulty=None)
        self.assertIsNone(match_questions(self.need, [r], set())[0]["difficulty"])

    def test_abstain(self):
        self.need.update(strategy="insufficient_evidence")
        self.assertEqual(match_questions(self.need, [resource(question())], set()), [])

    def test_first_step_to_candidates(self):
        from test_practice_strategy import sample, boundary
        bank = resource(question(), question("b", "边界编程", type="code_text", difficulty="standard"),
                        question("c", "综合练习", type="short_answer", difficulty="challenge"))
        for student, states, errors, target in [
            ("A", ["Bad"], [], "q1"), ("B", ["Bad"], [boundary()], "b"),
            ("C", ["Good", "Good"], [], "c")]:
            plan = build_practice_needs(*sample(student, states), recent_errors=errors)
            with self.subTest(student=student):
                items = match_questions(plan["needs"][0], [bank], set())
                self.assertEqual([q["item_id"] for q in items], [target])


if __name__ == "__main__":
    unittest.main()
