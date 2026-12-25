"""按单题知识点、题型和难度过滤候选，保留原有作业顺序。"""
from .profile_handoff import difficulty as normalize_level, subtype
from hashlib import sha256
import json
import re
import unicodedata
from collections import Counter


TYPES = ("boolean", "single_choice", "short_answer", "code_text")
LEVELS = ("foundation", "standard", "challenge")


# Replace the subject of a threshold statement only. Keep the predicate,
# negation, units, operators and consequences as part of the fingerprint.
_SCENE = re.compile(
    r"(^|[。！？，,;；!?])((?:(?!未|不|非|无|没|若|当|且|或|和|满|超过|低于|高于|达到|至少|至多)[一-龥]){2,10})"
    r"(?=(?:未满|满|不超过|超过|低于|高于|达到|至少|至多)\s*#)"
)
_PERSON = re.compile(
    r"(?:小(?!于|数|时|题|组|写|计|节|费|车|学|区)[一-龥]|[一-龥]同学)"
    r"(?=只有|有|没|持|带|能否|是否|可以|需|的|在|买|要|和|与|[，,。?？])"
)


def _normalize(text, names):
    text = " ".join(unicodedata.normalize("NFKC", text).split())
    text = re.sub(r"\d+(?:\.\d+)?", "#", text)
    # Preserve co-reference: two different people cannot collapse to one.

    def slot(match):
        return f"<人{names.setdefault(match[0], len(names))}>"

    text = _PERSON.sub(slot, text)
    return _SCENE.sub(r"\1<对象>", text)


def question_key(question):
    """题号只在资源内有效，跨资源按题干和选项内容去重。"""
    prompt = question.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return None
    names = {}
    stem = _normalize(prompt, names)
    labels = sorted(_normalize(choice["label"], names) for choice in question.get("choices", []))
    return stem, tuple(labels)


def matches_error(need, kind, tags):
    """V2 主练习须检验已确认的错因。无错因的诊断题仍按知识点选。"""
    if not need.get('v2') or not need.get('recent_errors'):
        return True
    if need["strategy"] == "targeted" and kind in ("boolean", "single_choice") and not tags:
        return True  # 未标注的前置题只能辅助，不能替代专项编程题。
    return any(error['error_type'] in tags for error in need['recent_errors'])


def match_questions(need, resources, completed, *, include_support=False):
    """resources 为已授权、已审核的资源，completed 为已提交题目的内容键。"""
    if need["strategy"] == "insufficient_evidence" or (need.get("v2") and not need.get("knowledge_point_id")):
        return []
    code = need["concept_id"]
    types = need["preferred_types"] or TYPES
    level = need["preferred_difficulty"]
    seen = set(completed)
    result = []
    for resource in resources:
        if resource.get("resource_purpose", "practice") != "practice":
            continue
        point = resource["knowledge_point_ids"].get(code)
        if not point or (need.get("knowledge_point_id") and need["knowledge_point_id"] != point):
            continue
        questions = resource["questions"]
        counts = Counter(q.get("item_id") for q in questions)
        for question in questions:
            if question.get("resource_purpose", "practice") != "practice":
                continue
            item = question.get("item_id")
            if not isinstance(item, str) or not item.strip() or counts[item] != 1:
                continue
            ids = question.get("knowledge_point_ids")
            if (not isinstance(ids, list) or point not in ids
                    or not all(isinstance(i, str) and i.strip() and i == i.strip() for i in ids)
                    or len(ids) != len(set(ids))):
                continue
            kind = question.get("type")
            if kind not in TYPES:
                continue
            # 旧版练习只保存整份资源的难度。
            difficulty = question.get("difficulty", resource.get("difficulty"))
            if need.get("v2"):
                difficulty = normalize_level(difficulty)
            elif difficulty in ("basic","medium","hard","基础","中等","困难"):
                difficulty = {"basic":"foundation","medium":"standard","hard":"challenge"}[normalize_level(difficulty)]
            # 专项练习可附带前置题，独立检索仍沿用原筛选条件。
            support = (include_support and need["strategy"] == "targeted"
                       and kind in ("boolean", "single_choice")
                       and difficulty in ("foundation", "standard", "basic", "medium"))
            if not support and (kind not in types or (level and difficulty != level)):
                continue
            if not need.get("v2") and difficulty is not None and difficulty not in LEVELS:
                continue
            key = question_key(question)
            if key is None or key in seen:
                continue
            tags = question.get("error_tags", [])
            if not isinstance(tags, list) or any(not isinstance(t, str) or not t.strip() for t in tags):
                continue
            if need.get("v2"):
                tags = [subtype(t) for t in tags]
                if question.get('error_subtype'):
                    tags.append(subtype(question['error_subtype']))
            if not matches_error(need, kind, tags):
                continue
            # 编排时待匹配关系明确后去重，避免无标签副本抢占专项题。
            if not include_support:
                seen.add(key)
            digest = sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()
            # 只传递定位信息，不返回题干、答案或作答内容。
            pin = {k: resource[k] for k in ("binding_id", "binding_version", "recipient_id",
                                            "resource_version_id", "publication_event_id")}
            result.append(dict(pin, item_id=item, type=kind, difficulty=difficulty,
                               concept_id=code, knowledge_point_id=point, error_tags=list(tags),
                               content_key=digest, composite=len(ids) > 1))
    return result
