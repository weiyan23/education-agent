"""Select evidence from a frozen teacher-confirmed source for each assessment item."""
import json
from pathlib import Path

from generation import assessment
from generation.workflow import fingerprint, validate_question, validate_review
from generation_candidate import CandidateError, build_real_snapshot

EXAMPLE = Path(__file__).resolve().parents[1] / "deliverables/03-demo/textbook-luna.json"
PLAN = dict(kind="exercise", difficulty="standard", sections=[
    dict(type=kind, count=1, points=score)
    for kind, score in zip(assessment.TYPES, (2, 4, 4, 10))
])
TASKS = (
    "考查 Java 整数关系表达式的结果，选项唯一，避免类型和运算符混淆。",
    "判断两个布尔条件只有一个成立时，逻辑或 || 的结果。不要混用按位或。",
    "解释 Java if / else if / else 条件分支的执行顺序和首个匹配之后的行为。",
    "写 Java Main 温度分档程序，标准输入一个 int 摄氏温度，不高于 -20 为严寒档，高于 -20 且低于 0 为寒冷档，0 及以上为非负档。"
    "明确恰好 -20 ℃ 属于严寒档，给出每档标准输出。评分时边界处理占 4 分，题面不写分值。",
)


def confirmed_points(source, targets):
    manifest = source.get("source_manifest") or {}
    points = []
    for code, identity in targets.items():
        match = next((p for p in manifest.get("confirmed", [])
                      if p["knowledge_point_id"] == identity and p["code"] == code
                      and p["status"] == "confirmed" and p["verified"]
                      and p["original"] and p["original"] in source["content"]["body_text"]), None)
        if not match or identity not in source["content"]["knowledge_point_ids"]:
            raise CandidateError("UNCONFIRMED_TEXTBOOK_POINT")
        points.append(match)
    if len({p["chapter"] for p in points}) != 1:
        raise CandidateError("SELECT_ONE_CHAPTER")
    return points


def is_sample(source, points, plan):
    if plan != PLAN or len(points) != len(TASKS):
        return False
    saved = json.loads(EXAMPLE.read_text(encoding="utf8"))
    return (source["source_manifest"]["version"] == saved["version"]
            and all(p[k] == row[k] for p, row in zip(points, saved["items"], strict=True)
                    for k in ("name", "page", "paragraph")))


def item_snapshot(source, points, plan, index, requirement, prior):
    point = points[index % len(points)]
    code = point["code"]
    spec = assessment.single_plan(plan, index)
    if is_sample(source, points, plan):
        requirement = TASKS[index] + "\n" + requirement
    if len(requirement) > 4000:
        raise CandidateError("REQUIREMENT_TOO_LONG")
    return build_real_snapshot(
        student_id=None, course_id=str(source["course_id"]), source_kind="course_material",
        targets={code: point["knowledge_point_id"]}, requirement=requirement,
        textbook_concepts={code: point["name"] + "：" + point["description"]},
        source_text=point["original"], source_id=str(source["id"]), source_hash=source["content_hash"],
        assessment=spec, difficulty_label=assessment.LEVELS[spec["difficulty"]], prior_prompts=prior)


def annotate(question, point, plan, *, sample=False):
    quote = question["source_locator"].partition(" · ")[2]
    if not quote or quote not in point["original"] or question["knowledge_point_ids"] != [point["knowledge_point_id"]]:
        raise CandidateError("TEXTBOOK_CITATION_MISMATCH")
    question["source_locator"] = f"{point.get('chapter_title', '教材')[:40]} · PDF 第 {point['page']} 页第 {point['paragraph']} 段 · {quote}"
    if sample:
        if question["type"] == "code_text":
            question["source_locator"] += "（温度阈值见同页第 11、12 段）"
        question["difficulty"] = plan["difficulty"]
        question["rubric"] = ("核心功能 4 分，边界处理 4 分（-20 ℃、0 ℃ 各 2 分），代码清晰 2 分。"
                              if question["type"] == "code_text"
                              else assessment.rubric(question["type"], question["maximum_score"]))


def replay(source, targets, plan):
    points = confirmed_points(source, targets)
    saved = json.loads(EXAMPLE.read_text(encoding="utf8"))
    if plan != PLAN or source["source_manifest"]["version"] != saved["version"]:
        raise ValueError("请使用样章原版与初测配置")
    items, matched, notes = [], [], ["Luna 实测题稿，导入不调用模型，须教师复核。"]
    for i, row in enumerate(saved["items"]):
        point = next((p for p in points if all(p[k] == row[k] for k in ("name", "page", "paragraph"))), None)
        if not point:
            raise ValueError("请确认并选择样章知识点：" + row["name"])
        matched.append(point)
        draft, review = row["question"], row["review"]
        request = dict(target_concept_ids=[row["code"]], assessment=assessment.single_plan(plan, i),
                       requirements=["原文\n" + point["original"]])
        validate_question(request, draft)
        if fingerprint(draft) != row["question_sha256"]:
            raise ValueError("题稿内容发生变化")
        notes.append(f"第 {i+1} 题")
        if review is None and i == 2 and row.get("review_error") == "QUESTION_HASH_MISMATCH":
            notes.append("模型审核未能绑定原稿，未通过审核校验。请教师独立复核题干与参考答案。")
        else:
            validate_review(request, draft, review)
            if any(c["status"] == "fail" for c in review["checks"]):
                raise ValueError("题稿未通过模型审核")
            notes.extend(f"{c['dimension']} · {c['status']} · {c['reason']}" for c in review["checks"])
        items.append(dict(draft["items"][0], concept=point["code"]))
    if set(targets) != {p["code"] for p in matched}:
        raise ValueError("请选择与初测一致的知识点")
    content, restricted = assessment.project(plan, items, targets, source["content"]["body_text"],
                                              str(source["id"]), source["content_hash"])
    for question, point in zip(content["questions"], matched, strict=True):
        annotate(question, point, plan, sample=True)
    content["title"] = "条件与逻辑初测 · 4 题 · 20 分"
    restricted["grading_notes"] = "\n".join(notes)
    return content, restricted
