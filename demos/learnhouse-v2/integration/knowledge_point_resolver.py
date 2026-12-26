"""课程正式知识点规范化、改名映射与别名合并解析器（零 schema.sql DDL 改动）。

复用 `ea.knowledge_point.definition`（JSONB）承载教材确认状态、别名与合并关系：
- 未经教师确认的候选项：`definition.status == "candidate"` 或 `definition.confirmed is False`
  → 排除出正式画像与推荐范围，不把教材候选项当成学习证据。
- 正式知识点改名：主键 `id` 不变，更新 `label` → 自动以最新 `label` 展示，历史作答可完整查回。
- 别名合并（如“或运算”合并到“逻辑或”）：
  - 旧知识点记录保留外键（保护历史 `ea.evidence_event` 不失效），在 `definition` 中声明
    `merged_into_id` / `merged_into_code` 或 `status: "merged"`；
  - 正式知识点可在 `definition` 中声明 `aliases` / `merged_from_ids` / `merged_from_codes`；
  - 解析器将所有旧 ID/code 统一映射至正式知识点（canonical），并按 `submission_id` 去重，确保
    历史记录完整保留且作答次数绝不增加。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Sequence


def _parse_definition(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {}
    return {}


def is_candidate_knowledge_point(row: Mapping[str, Any]) -> bool:
    """判断知识点是否为未经教师确认的教材解析候选项。"""
    defn = _parse_definition(row.get("definition"))
    if defn.get("confirmed") is False:
        return True
    status = str(defn.get("status") or "").strip().lower()
    return status in ("candidate", "unconfirmed", "draft", "rejected")


@dataclass(frozen=True)
class ResolvedKnowledgePoints:
    """课程正式知识点规范化视图。"""

    canonical_kps: tuple[dict[str, Any], ...]
    id_to_canonical_id: dict[str, str]
    code_to_canonical_code: dict[str, str]
    raw_id_to_canonical_code: dict[str, str]
    canonical_id_to_code: dict[str, str]
    canonical_code_to_id: dict[str, str]
    canonical_labels: dict[str, str]
    canonical_id_to_label: dict[str, str]
    excluded_candidate_ids: frozenset[str]

    def resolve_id(self, raw_id: Any) -> str | None:
        if raw_id is None:
            return None
        key = str(raw_id)
        if key in self.excluded_candidate_ids:
            return None
        return self.id_to_canonical_id.get(key)

    def resolve_code(self, raw_code: Any) -> str | None:
        if raw_code is None:
            return None
        key = str(raw_code).strip()
        if not key:
            return None
        return self.code_to_canonical_code.get(key)


def resolve_course_knowledge_points(kp_rows: Sequence[Mapping[str, Any]]) -> ResolvedKnowledgePoints:
    """将课程内 `ea.knowledge_point` 行解析为去重、合并别名、过滤候选项后的正式知识点表。"""
    active_rows: list[dict[str, Any]] = []
    excluded_candidates: set[str] = set()

    for r in kp_rows:
        if not isinstance(r, Mapping) or r.get("id") is None or not r.get("code"):
            continue
        rid = str(r["id"])
        if is_candidate_knowledge_point(r):
            excluded_candidates.add(rid)
            continue
        defn = _parse_definition(r.get("definition"))
        raw_ver = r.get("version")
        try:
            ver_num = int(raw_ver)
        except (TypeError, ValueError):
            ver_num = 1
        active_rows.append({
            "id": rid,
            "code": str(r["code"]).strip(),
            "version": ver_num,
            "label": str(r.get("label") or r["code"]).strip(),
            "definition": defn,
        })

    # 针对 append-only 的 ea.knowledge_point 表：同一 code 存在多 version 时，
    # 最高 version 行代表该知识点的最新正式定义（如改名或追加别名合并），低版本行自动归并至最高版本。
    active_rows.sort(key=lambda x: (x["code"], x["version"], x["id"]))
    by_id = {r["id"]: r for r in active_rows}
    by_code: dict[str, dict[str, Any]] = {}
    for r in active_rows:
        by_code[r["code"]] = r  # 已按 version 升序排列，最终保留最高 version
    by_label = {r["label"]: r for r in active_rows}

    # 构造直接合并指针 parent_id[old_id] = target_id
    parent_id: dict[str, str] = {}

    # 0. 同 code 低版本自动指向最高版本
    for r in active_rows:
        latest_same_code = by_code[r["code"]]
        if r["id"] != latest_same_code["id"]:
            parent_id[r["id"]] = latest_same_code["id"]

    # 1. 读取旧知识点自身的 merged_into_id / merged_into_code
    for r in active_rows:
        defn = r["definition"]
        target_id = None
        if defn.get("merged_into_id"):
            cand = str(defn["merged_into_id"])
            if cand in by_id and cand != r["id"]:
                target_id = cand
        if target_id is None and defn.get("merged_into_code"):
            t_row = by_code.get(str(defn["merged_into_code"]).strip())
            if t_row and t_row["id"] != r["id"]:
                target_id = t_row["id"]
        if target_id is not None:
            parent_id[r["id"]] = target_id

    # 2. 读取正式知识点声明的 merged_from_ids / merged_from_codes / aliases
    for r in active_rows:
        if r["id"] in parent_id:
            continue
        defn = r["definition"]
        for old_id in (defn.get("merged_from_ids") or []):
            oid = str(old_id)
            if oid in by_id and oid != r["id"] and oid not in parent_id:
                parent_id[oid] = r["id"]
        for old_code in (defn.get("merged_from_codes") or []):
            old_c = str(old_code).strip()
            for o_row in active_rows:
                if o_row["code"] == old_c and o_row["id"] != r["id"] and o_row["id"] not in parent_id:
                    parent_id[o_row["id"]] = r["id"]
        for alias in (defn.get("aliases") or []):
            alias_s = str(alias).strip()
            if not alias_s:
                continue
            o_row = by_label.get(alias_s) or by_code.get(alias_s)
            if o_row and o_row["id"] != r["id"] and o_row["id"] not in parent_id:
                o_defn = o_row["definition"]
                # 若别名行本身不是正式被合并目标（或显式标了 merged），自动归并至当前正式知识点
                if o_defn.get("status") == "merged" or not (
                    o_defn.get("aliases") or o_defn.get("merged_from_ids") or o_defn.get("merged_from_codes")
                ):
                    parent_id[o_row["id"]] = r["id"]

    # 3. 路径压缩（带环检测防死循环）
    def find_root(node_id: str) -> str:
        visited: set[str] = set()
        curr = node_id
        while curr in parent_id and curr not in visited:
            visited.add(curr)
            nxt = parent_id[curr]
            if nxt in visited:
                break
            curr = nxt
        return curr

    id_to_canonical_id: dict[str, str] = {}
    code_to_canonical_code: dict[str, str] = {}
    raw_id_to_canonical_code: dict[str, str] = {}
    merged_from_ids_map: dict[str, list[str]] = {}
    merged_from_codes_map: dict[str, list[str]] = {}
    aliases_map: dict[str, list[str]] = {}

    for r in active_rows:
        root_id = find_root(r["id"])
        root = by_id[root_id]
        id_to_canonical_id[r["id"]] = root_id
        code_to_canonical_code[r["code"]] = root["code"]
        raw_id_to_canonical_code[r["id"]] = root["code"]

        aliases_bucket = aliases_map.setdefault(root_id, [])
        for a in (r["definition"].get("aliases") or []):
            a_str = str(a).strip()
            if a_str and a_str != root["label"] and a_str not in aliases_bucket:
                aliases_bucket.append(a_str)

        if r["id"] != root_id:
            merged_from_ids_map.setdefault(root_id, []).append(r["id"])
            merged_from_codes_map.setdefault(root_id, []).append(r["code"])
            if r["label"] != root["label"] and r["label"] not in aliases_bucket:
                aliases_bucket.append(r["label"])

    canonical_list: list[dict[str, Any]] = []
    canonical_id_to_code: dict[str, str] = {}
    canonical_code_to_id: dict[str, str] = {}
    canonical_labels: dict[str, str] = {}
    canonical_id_to_label: dict[str, str] = {}

    for r in sorted(active_rows, key=lambda x: x["code"]):
        if id_to_canonical_id.get(r["id"]) != r["id"]:
            continue
        cid = r["id"]
        ccode = r["code"]
        clabel = r["label"]
        canonical_id_to_code[cid] = ccode
        canonical_code_to_id[ccode] = cid
        canonical_labels[ccode] = clabel
        canonical_id_to_label[cid] = clabel
        canonical_list.append({
            "id": cid,
            "code": ccode,
            "label": clabel,
            "aliases": list(aliases_map.get(cid, [])),
            "merged_from_ids": list(merged_from_ids_map.get(cid, [])),
            "merged_from_codes": list(merged_from_codes_map.get(cid, [])),
        })

    return ResolvedKnowledgePoints(
        canonical_kps=tuple(canonical_list),
        id_to_canonical_id=id_to_canonical_id,
        code_to_canonical_code=code_to_canonical_code,
        raw_id_to_canonical_code=raw_id_to_canonical_code,
        canonical_id_to_code=canonical_id_to_code,
        canonical_code_to_id=canonical_code_to_id,
        canonical_labels=canonical_labels,
        canonical_id_to_label=canonical_id_to_label,
        excluded_candidate_ids=frozenset(excluded_candidates),
    )


def normalize_states_with_resolved_kps(
    raw_states: Mapping[str, Any],
    resolved: ResolvedKnowledgePoints,
    *,
    include_unattempted: bool = True,
) -> dict[str, dict[str, Any]]:
    """按最新正式知识点表归并 `states`（处理改名、合并及补充未作答新知识点为 unknown）。"""
    merged: dict[str, dict[str, Any]] = {}
    # 状态优先级：conflict > bad > good > unknown（当同时存在 good 与 bad 时归为 conflict）
    seen_flags: dict[str, set[str]] = {}

    for raw_kp_id, entry in (raw_states or {}).items():
        if not isinstance(entry, Mapping):
            continue
        cid = resolved.resolve_id(raw_kp_id)
        if cid is None:
            # 容错：若历史数据中的 UUID 不在当前列表（如极简单测），保留原样
            if str(raw_kp_id) in resolved.excluded_candidate_ids:
                continue
            cid = str(raw_kp_id)
        st = str(entry.get("state") or "unknown")
        ev_ids = [str(x) for x in (entry.get("evidence_ids") or [])]
        if cid not in merged:
            merged[cid] = {
                **dict(entry),
                "state": st,
                "evidence_ids": list(dict.fromkeys(ev_ids)),
            }
            seen_flags[cid] = {st}
        else:
            seen_flags[cid].add(st)
            existing_evs = merged[cid].get("evidence_ids") or []
            merged[cid]["evidence_ids"] = list(dict.fromkeys(list(existing_evs) + ev_ids))
            flags = seen_flags[cid]
            if "conflict" in flags or ("good" in flags and "bad" in flags):
                merged[cid]["state"] = "conflict"
            elif "bad" in flags:
                merged[cid]["state"] = "bad"
            elif "good" in flags:
                merged[cid]["state"] = "good"
            else:
                merged[cid]["state"] = "unknown"
            if entry.get("reason") and merged[cid].get("state") in ("bad", "conflict"):
                merged[cid]["reason"] = entry["reason"]

    if include_unattempted:
        for kp in resolved.canonical_kps:
            cid = kp["id"]
            if cid not in merged:
                merged[cid] = {
                    "state": "unknown",
                    "evidence_ids": [],
                    "reason": "课程已确认知识点，学生尚未作答，掌握情况保留为未知。",
                }

    return merged
