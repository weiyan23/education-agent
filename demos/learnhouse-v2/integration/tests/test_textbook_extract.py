"""Offline textbook checks. No API call or student code execution."""
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

DEMO = Path(__file__).resolve().parents[2]
MATERIAL = DEMO / "deliverables" / "03-demo"
for folder in (DEMO.parents[1], DEMO / "integration"):
    if str(folder) not in sys.path:
        sys.path.append(str(folder))

import textbook_extract as tx


class TextbookExtraction(unittest.TestCase):
    def setUp(self):
        self.data = (MATERIAL / "think-java-5.pdf").read_bytes()
        self.book = tx.parse_pdf(self.data)

    def test_sample_locations(self):
        self.assertEqual(self.book["chapters"], [dict(title="第 5 章 条件与逻辑", start=1, end=4)])
        saved = json.loads((MATERIAL / "textbook-candidates.json").read_text("utf8"))
        self.assertGreater(len(saved), 20)
        self.assertTrue(any(not item["verified"] for item in saved))
        for item in saved:
            page = self.book["pages"][item["page"] - 1]
            para = page["paragraphs"][item["paragraph"] - 1]
            self.assertEqual(item["quote"], para["text"])

    def test_blank_pages_and_scans(self):
        import pypdfium2 as pdf
        for blank in (True, False):
            output = io.BytesIO()
            with (pdf.PdfDocument.new() if blank else pdf.PdfDocument(self.data)) as doc:
                doc.new_page(100, 100).close()
                doc.save(output)
            if blank:
                with self.assertRaisesRegex(ValueError, "文字版"):
                    tx.parse_pdf(output.getvalue())
            else:
                book = tx.parse_pdf(output.getvalue())
                self.assertTrue(book["pages"][-1]["blank"])
                self.assertNotEqual(book["version"], self.book["version"])
                with self.assertRaisesRegex(ValueError, "没有可提取"):
                    tx.extract(book, 5, 5, None)

    def test_bad_file_or_range(self):
        with self.assertRaises(ValueError):
            tx.parse_pdf(b"not pdf")
        with self.assertRaises(ValueError):
            tx.extract(self.book, 0, 1, None)

    @patch.object(tx, "read_env", return_value={
        "ZZZ_WEAK_MODEL": "gpt-5.6-luna", "ZZZ_BASE_URL": "https://example.org",
        "ZZZ_API_KEY": "unused",
    })
    def test_budget_source_and_single_attempt(self, _):
        budget = Mock()
        transport = budget.wrap.return_value
        rows = [[3, 5, "逻辑或", "至少一个为真", "逻辑或 ||"],
                [3, 5, "错误", "不存在", "伪造片段"],
                [1, 4, "越界", "本次未选择", "关系表达式"]]
        transport.return_value = {"choices": [{"message": {"content": json.dumps(rows)}}]}
        items = tx.extract(self.book, 3, 3, None, budget)
        self.assertEqual([item["verified"] for item in items], [True, False, False])
        budget.wrap.assert_called_once_with(tx.send_chat)
        transport.assert_called_once()
        self.assertNotIn("关系表达式", transport.call_args.args[2]["messages"][1]["content"])
