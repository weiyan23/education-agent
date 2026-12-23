import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT.parents[2])]
from textbook_generation import EXAMPLE, PLAN, annotate, confirmed_points, item_snapshot, replay


class TextbookGenerationTests(unittest.TestCase):
    def setUp(self):
        self.points = [dict(status="confirmed", verified=True, knowledge_point_id=f"id{i}",
                            code=f"textbook.{i}", chapter=1, chapter_title="第 5 章", page=i+1, paragraph=2,
                            name=f"知识点{i}", description="定义", original=f"第{i}份资料")
                       for i in range(4)]
        self.source = dict(course_id=2, id="source", content_hash="hash",
                           content=dict(body_text="\n".join(p["original"] for p in self.points),
                                        knowledge_point_ids=[p["knowledge_point_id"] for p in self.points]),
                           source_manifest=dict(version="hash", confirmed=self.points))
        self.targets = {p["code"]:p["knowledge_point_id"] for p in self.points}

    def test_selected_evidence_only(self):
        points = confirmed_points(self.source, self.targets)
        snapshot = item_snapshot(self.source, points, PLAN, 3, "初测", [])
        self.assertEqual(snapshot.target_concept_ids, ("textbook.3",))
        self.assertEqual(snapshot.requirements[-1].split("\n")[1], "第3份资料")
        self.assertEqual("初测", snapshot.requirements[0])

    def test_refuse_unconfirmed_outside_scope_or_wrong_chapter(self):
        for key, invalid in [("status", "review"), ("verified", False), ("original", "其他教材"),
                             ("knowledge_point_id", "wrong"), ("chapter", 2)]:
            with self.subTest(key=key):
                initial = self.points[0][key]
                self.points[0][key] = invalid
                with self.assertRaises(ValueError):
                    confirmed_points(self.source, self.targets)
                self.points[0][key] = initial

    def test_reject_citation_of_another_paragraph(self):
        with self.assertRaises(ValueError):
            annotate(dict(knowledge_point_ids=["id0"], source_locator="正文 · 第1份资料"), self.points[0], PLAN)

    def test_saved_draft_binds_course_ids_and_source(self):
        saved = json.loads(EXAMPLE.read_text(encoding="utf8"))
        for row, point in zip(saved["items"], self.points, strict=True):
            point.update(name=row["name"], page=row["page"], paragraph=row["paragraph"],
                         original=row["question"]["items"][0]["quote"])
        from textbook_extract import parse_pdf
        refs = parse_pdf((EXAMPLE.parent / "think-java-5.pdf").read_bytes())["pages"][3]["paragraphs"][10:13]
        self.points[-1].update(passages=refs, original=refs[-1]["text"])
        self.source["content"]["body_text"] = "\n".join(
            [p["original"] for p in self.points[:3]] + [r["text"] for r in refs])
        with self.assertRaises(ValueError):
            replay(self.source, self.targets, PLAN)
        self.source["source_manifest"]["version"] = saved["version"]
        snapshot = item_snapshot(self.source, self.points, PLAN, 3, "初测", [])
        self.assertEqual("初测", snapshot.requirements[0])
        for ref in refs:
            self.assertIn(ref["text"], snapshot.requirements[-1])
        self.assertIn("-20", snapshot.requirements[-1])
        self.assertIn("t < 0", snapshot.requirements[-1])
        content, keys = replay(self.source, self.targets, PLAN)
        self.assertIn("未通过审核校验", keys["grading_notes"])
        self.assertIn("第 11、12 段", content["questions"][-1]["source_locator"])
        self.assertEqual(len(keys["answers"]), 4)
        self.assertEqual([q["maximum_score"] for q in content["questions"]], [2, 4, 4, 10])
        self.assertIn("边界处理 4 分", content["questions"][-1]["rubric"])
        for q, p in zip(content["questions"], self.points):
            self.assertEqual(q["knowledge_point_ids"], [p["knowledge_point_id"]])
            self.assertIn(f"第 {p['page']} 页第 {p['paragraph']} 段", q["source_locator"])
        self.points[-1]["paragraph"] += 1
        with self.assertRaises(ValueError):
            replay(self.source, self.targets, PLAN)

    def test_reuse_across_chapters_requires_the_selected_occurrence(self):
        original = self.points[0]
        original["id"] = "first"
        other = dict(original, id="second", chapter=2, page=9, original="第二章的后半段")
        self.points.append(other)
        self.source["content"]["body_text"] += "甲" * 5000 + other["original"]
        targets = {original["code"]: "id0"}
        for selection in (None, {"id0": "from-another-version"}, {"id1": "second"}):
            with self.assertRaises(ValueError):
                confirmed_points(self.source, targets, selection)
        selected = confirmed_points(self.source, targets, {"id0": "second"})
        prompt = item_snapshot(self.source, selected, PLAN, 0, "按教材出题", []).requirements[-1]
        self.assertIn(other["original"], prompt)
        self.assertNotIn(original["original"], prompt)
        self.assertEqual(selected[0]["page"], 9)
