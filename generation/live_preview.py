"""Best-effort private preview for a running teacher-owned generation task."""
import json
from pathlib import Path
from time import monotonic

from profiling.run_store import atomic_json

PREVIEW_NAME = "live-draft.json"
PREVIEW_CHARS = 32_000
_STEPS = {
    "v1.generate": ("draft", 1), "v1.review": ("review", 1),
    "v2.generate": ("draft", 2), "v2.review": ("review", 2),
}


class LivePreview:
    def __init__(self, output):
        self.path = Path(output) / PREVIEW_NAME
        self.step = None
        self.text = ""
        self.truncated = False
        self.written = 0.0

    def begin(self, step):
        if step not in _STEPS:
            return
        self.step = step
        if _STEPS[step][0] == "draft":
            self.text, self.truncated = "", False
        self.flush()

    def append(self, delta):
        first = not self.text
        remaining = PREVIEW_CHARS - len(self.text)
        self.text += delta[:remaining]
        self.truncated = self.truncated or len(delta) > remaining
        if first or monotonic() - self.written >= 0.2:
            self.flush()

    def flush(self):
        if self.step is None:
            return
        phase, round_no = _STEPS[self.step]
        self.written = monotonic()
        try:
            atomic_json(self.path, {"phase": phase, "round": round_no, "text": self.text,
                                    "truncated": self.truncated})
        except OSError:
            # An advisory preview must not reject a paid completion.
            pass


def _task_json(storage, task_id, name, limit):
    root = Path(storage).resolve()
    path = root / str(task_id) / "output" / name
    try:
        if not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def read_preview(storage, task_id):
    data = _task_json(storage, task_id, PREVIEW_NAME, PREVIEW_CHARS * 6 + 512)
    if (not data or (data.get("phase"), data.get("round")) not in _STEPS.values()
            or not isinstance(data.get("text"), str) or len(data["text"]) > PREVIEW_CHARS
            or type(data.get("truncated")) is not bool):
        return None
    return {k: data[k] for k in ("phase", "round", "text", "truncated")}


def read_rejection_feedback(storage, task_id):
    from generation.workflow import DIMENSIONS

    report = _task_json(storage, task_id, "generation.json", 8_000_000)
    if not report or report.get("schema") != "generation-result-v1" or report.get("status") != "rejected":
        return []
    versions = report.get("versions")
    if not isinstance(versions, list) or not 1 <= len(versions) <= 2:
        return []
    feedback = []
    for number, item in enumerate(versions, 1):
        if not isinstance(item, dict) or item.get("version") != number:
            return []
        review = item.get("review")
        checks = review.get("checks") if isinstance(review, dict) else None
        if not isinstance(checks, list) or len(checks) > len(DIMENSIONS):
            return []
        failures = []
        for check in checks:
            if (not isinstance(check, dict) or check.get("status") != "fail"
                    or check.get("dimension") not in DIMENSIONS
                    or not isinstance(check.get("reason"), str)):
                continue
            location = check.get("location")
            failures.append({"dimension": check["dimension"], "reason": check["reason"][:750],
                             "location": location[:220] if isinstance(location, str) else ""})
        if failures:
            feedback.append({"round": number, "failures": failures})
    return feedback
