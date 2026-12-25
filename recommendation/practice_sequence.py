"""按正式 B 的知识目标编排练习，保留每道题的证据。"""
from .question_matching import TYPES, matches_error


_GOALS = {
    "boolean": "检查概念理解",
    "single_choice": "巩固逻辑判断",
    "short_answer": "解释解题思路",
    "code_text": "通过编程验证知识迁移",
}
_PINS = ("binding_id", "binding_version", "recipient_id", "resource_version_id",
         "publication_event_id", "item_id", "knowledge_point_id", "concept_id", "type", "difficulty")


def match_relations(need, item, source_types):
    """原题型按（知识点、证据）读取。None 表示缺少判断依据。"""
    code = need["concept_id"]
    ids = need["evidence_ids"]
    errors = need["recent_errors"]
    if any(e["evidence_id"] not in ids for e in errors):
        raise ValueError("错误记录未被本知识点引用")
    tags = item["error_tags"]
    hits = [e for e in errors if e["error_type"] in tags]
    # 同题型须对应实际作答，不能由目标题型倒推。
    refs = list(dict.fromkeys(e["evidence_id"] for e in (hits or errors))) or list(ids)
    if need.get('v2') and errors:
        kinds = [e['question_type'] for e in (hits or errors)]
    else:
        kinds = [source_types.get((code, eid)) for eid in refs]
    same_type = True if item["type"] in kinds else (
        False if kinds and all(k in TYPES for k in kinds) else None)
    relations = {
        "same_concept": code == item["concept_id"],
        "same_error_type": bool(hits) if errors and tags else None,
        "same_question_type": same_type,
    }
    return relations, refs, list(dict.fromkeys(e["error_type"] for e in hits))


def _eligible(need, item, relations, errors):
    strategy = need["strategy"]
    kind, level = item["type"], item["difficulty"]
    if not relations["same_concept"] or kind not in TYPES:
        return False
    if not matches_error(need, kind, item["error_tags"]):
        return False
    v2 = need.get("v2")
    basic, medium = ("basic", "medium") if v2 else ("foundation", "standard")
    if strategy == "foundation":
        return level == basic and kind in ("boolean", "single_choice")
    if strategy == "targeted":
        boundary = "boundary_omission" if v2 else "boundary_condition"
        if kind == "code_text":
            return level == medium and boundary in errors
        # 旧版只有单选前置题允许无标签，V2 也允许判断题。
        return (kind in ("boolean", "single_choice") and level in (basic, medium)
                and (boundary in errors or (not item["error_tags"] and (v2 or kind == "single_choice"))))
    if strategy == "extension":
        if v2:
            return kind == "code_text" and level in ("medium", "hard") and item["composite"]
        return level == "challenge" and item["composite"]
    if v2 and need["preferred_types"] == ["code_text"]:
        return bool(errors) and level in (basic, medium)
    return strategy == "diagnostic" and (not v2 or level == basic)


def _priority(strategy, item, relations):
    # 同分候选按内容与发布标识固定顺序，避免依赖数据库返回顺序。
    stage = TYPES.index(item["type"]) if strategy in ("foundation", "targeted") else 0
    return (stage, relations["same_error_type"] is not True,
            relations["same_question_type"] is not True,
            item["content_key"], item["item_id"], item["resource_version_id"], item["binding_id"])


def build_practice_sequence(plan, candidates, *, source_types=None):
    """输入同一版本的需求与候选。主推荐和实际练习顺序分别标记。"""
    if plan.get("schema") != "practice-needs-v1" or plan["decision"] not in (
            "recommend", "insufficient_evidence"):
        raise ValueError("练习需求无效")
    result = dict(schema="practice-sequence-v1", student_id=plan["student_id"],
                  profile_version_id=plan["profile_version_id"], items=[], outcomes=[])
    if plan["decision"] == "insufficient_evidence":
        return dict(result, state="insufficient_evidence")

    used = {}
    for need in plan["needs"]:
        code, strategy = need["concept_id"], need["strategy"]
        outcome = dict(concept_id=code, strategy=strategy, state="insufficient_evidence")
        if need.get("v2"):
            outcome["error_type"] = next((e["error_type"] for e in need["recent_errors"]), None)
            outcome["v2"] = True
        result["outcomes"].append(outcome)
        if strategy == "insufficient_evidence" or not need["evidence_ids"]:
            continue
        ranked = []
        for item in candidates.get(code, []):
            relations, refs, errors = match_relations(need, item, source_types or {})
            if not _eligible(need, item, relations, errors):
                continue
            entry = {key: item[key] for key in _PINS}
            if need.get("v2"):
                related = [e for e in need["recent_errors"] if not errors or e["error_type"] in errors]
                entry["event_ids"] = list(dict.fromkeys(e["event_id"] for e in related)) or need["event_ids"]
                entry["source_items"] = [dict(evidence_id=e["event_id"],item_id=e["item_id"],
                                              question_type=e["question_type"],error_subtype=e["error_type"])
                                         for e in related]
            goal = _GOALS[item["type"]]
            if strategy == "extension":
                goal = "综合运用多个知识点"
            elif strategy == "diagnostic":
                goal = "通过练习进一步确认理解情况"
            entry.update(match_relations=relations, evidence_ids=refs, matched_errors=errors,
                         learning_goal=goal, strategy=strategy)
            ranked.append((_priority(strategy, item, relations), item["content_key"], entry))
        ranked.sort(key=lambda row: row[0])
        # 专项编程题优先保留，前置题不能替代主推荐。
        targets = [row for row in ranked if strategy != "targeted" or row[2]["type"] == "code_text"]
        main = next((row for row in targets if row[1] not in used), None)
        if main is None:
            outcome["state"] = "deferred" if strategy == "extension" else "no_content"
            # 同一道综合题只展示一次，保留额外知识点的证据和题目位置。
            for _, key, entry in targets:
                previous = used[key]
                if (previous["resource_version_id"], previous["item_id"]) == (
                        entry["resource_version_id"], entry["item_id"]):
                    outcome.update(state="covered", rank=previous["rank"],
                                   evidence_ids=entry["evidence_ids"], match_relations=entry["match_relations"])
                    break
            continue
        outcome["state"] = "ready"
        for row in ranked:
            _, key, entry = row
            if key in used or (key == main[1] and row is not main):
                continue
            used[key] = entry
            entry.update(rank=len(result["items"]) + 1, primary=row is main)
            result["items"].append(entry)
    states = {o["state"] for o in result["outcomes"]}
    if result["items"]:
        state = "partial" if "no_content" in states else "ready"
    elif "no_content" in states:
        state = "no_content"
    else:
        state = "deferred" if "deferred" in states else "insufficient_evidence"
    return dict(result, state=state)
