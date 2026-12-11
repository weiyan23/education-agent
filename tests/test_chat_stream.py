import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from generation.live_preview import LivePreview, PREVIEW_NAME, read_preview, read_rejection_feedback
from profiling.chat_stream import read_chat_stream


def event(delta, finish=None, usage=None):
    return b"data: " + json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                                  "usage": usage}).encode() + b"\n\n"


class ChatStreamTests(unittest.TestCase):
    def test_reassembles_json_and_emits_only_visible_chunks(self):
        response = io.BytesIO(b": keep alive\n\n" + event({"reasoning_content": "private"}) +
                              event({"content": '{"title":'}) + event({"content": '"条件判断"}'}) +
                              event({}, "stop", {"completion_tokens": 12}) + b"data: [DONE]\n\n")
        observed = []
        result = read_chat_stream(response, observed.append)
        self.assertEqual(observed, ['{"title":', '"条件判断"}'])
        self.assertEqual(result["choices"][0]["message"], {"content": '{"title":"条件判断"}'})
        self.assertEqual(result["choices"][0]["finish_reason"], "stop")
        self.assertEqual(result["usage"]["completion_tokens"], 12)

    def test_interrupted_stream_cannot_be_treated_as_complete(self):
        with self.assertRaisesRegex(ValueError, "completion marker"):
            read_chat_stream(io.BytesIO(event({"content": "{}"}, "stop")))

    def test_finish_reason_is_not_overridden(self):
        result = read_chat_stream(io.BytesIO(event({"content": "partial"}, "length") + b"data: [DONE]\n"))
        self.assertEqual(result["choices"][0]["finish_reason"], "length")

    def test_preview_contains_only_the_draft_and_resets_on_revision(self):
        with TemporaryDirectory() as tmp:
            storage = Path(tmp)
            output = storage / "job" / "output"
            output.mkdir(parents=True)
            preview = LivePreview(output)
            preview.begin("v1.generate")
            preview.append("first")
            self.assertEqual(read_preview(storage, "job")["text"], "first")
            preview.begin("v1.review")
            review = read_preview(storage, "job")
            self.assertEqual((review["phase"], review["text"]), ("review", "first"))
            preview.begin("v2.generate")
            new = read_preview(storage, "job")
            self.assertEqual((new["round"], new["text"]), (2, ""))
            self.assertTrue((output / PREVIEW_NAME).is_file())

    def test_rejected_report_releases_failed_checks_only(self):
        with TemporaryDirectory() as tmp:
            storage = Path(tmp)
            output = storage / "job" / "output"
            output.mkdir(parents=True)
            report = {"schema": "generation-result-v1", "status": "rejected", "versions": [
                {"version": 1, "question": {"reference_code": "not returned"}, "review": {"checks": [
                    {"dimension": "correctness", "status": "fail", "reason": "Wrong sample", "location": "Sample 3",
                     "reasoning_content": "not returned"},
                    {"dimension": "clarity", "status": "pass", "reason": "fine"},
                ]}},
            ]}
            (output / "generation.json").write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(read_rejection_feedback(storage, "job"), [{"round": 1, "failures": [
                {"dimension": "correctness", "reason": "Wrong sample", "location": "Sample 3"},
            ]}])
