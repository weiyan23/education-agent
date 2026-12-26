"""将版本化练习需求映射到当前学生可用的已审核单题。"""
from recommendation.question_matching import match_questions, question_key
from src.education import business as b
from recommendation.practice_sequence import build_practice_sequence
from src.education import recommendation_import as ri
from src.education.security import fail


async def _approved(db, actor, course, bindings):
    # 审核必须对应本次发布的资源版本和策略，自动发布不能代替教师审核。
    rows = await b.rows(db, """
        SELECT ab.id AS binding_id, v.id AS resource_version_id, pub.id AS publication_event_id,
               ARRAY(SELECT k.id::text FROM ea.knowledge_point k
                     WHERE k.org_id=ab.org_id AND k.course_id=ab.course_id
                       AND v.content->'knowledge_point_ids' @> jsonb_build_array(k.id)) AS point_ids,
               v.content->'questions' AS questions, COALESCE(v.content->>'difficulty',v.source_manifest->>'difficulty') AS difficulty
        FROM ea.assignment_binding ab
        JOIN ea.resource_version v ON v.id=ab.resource_version_id
        JOIN ea.resource r ON r.id=v.resource_id
        JOIN ea.publication_event pub ON pub.id=ab.publication_event_id
        JOIN ea.content_check c ON c.id=pub.review_id AND c.resource_version_id=v.id
             AND c.policy_version_id=pub.policy_version_id
        WHERE ab.org_id=:org AND ab.course_id=:course AND ab.id=ANY(CAST(:bindings AS uuid[]))
          AND ab.rules_snapshot->'personal_practice' IS NULL
          AND (v.content->'assessment'->>'kind') IS DISTINCT FROM 'exam'
          AND (v.source_manifest->'assessment'->>'kind') IS DISTINCT FROM 'exam'
          AND r.kind='exercise' AND COALESCE(v.source_manifest->>'resource_kind','exercise')='exercise'
          AND COALESCE(v.source_manifest->>'resource_purpose','practice')='practice'
          AND COALESCE(v.content->>'resource_purpose','practice')='practice'
          AND pub.action='publish' AND c.check_kind='human_review' AND c.verdict='approve'
          AND NOT EXISTS (SELECT 1 FROM ea.content_check later
              WHERE later.resource_version_id=v.id AND later.check_kind='human_review'
                AND later.verdict='reject' AND later.created_at>=c.created_at)
    """, org=actor.org_id, course=course, bindings=list(bindings))
    # 综合题的每个编号都必须属于本课程和该资源，保留原题序。
    for row in rows:
        allowed = set(row["point_ids"])
        for question in row["questions"] or []:
            ids = question.get("knowledge_point_ids")
            if not isinstance(ids, list) or not all(isinstance(i, str) and i in allowed for i in ids):
                question["knowledge_point_ids"] = []
    return {str(row["binding_id"]): row for row in rows}


async def _completed(db, actor, course):
    # 只查本人本课程的正式提交。草稿可继续，历史版本也参与去重。
    rows = await b.rows(db, """
        SELECT DISTINCT q->>'prompt' AS prompt, COALESCE(q->'choices','[]'::jsonb) AS choices
        FROM ea.submission s
        JOIN ea.attempt a ON a.id=s.attempt_id
        JOIN ea.resource_version v ON v.id=a.resource_version_id
        CROSS JOIN LATERAL jsonb_array_elements(v.content->'questions') q
        WHERE s.org_id=:org AND s.course_id=:course AND s.student_id=:student
          AND a.status='submitted' AND EXISTS (
              SELECT 1 FROM jsonb_array_elements(s.answer_snapshot->'answers') ans
              WHERE ans->>'item_id'=q->>'item_id')
    """, org=actor.org_id, course=course, student=actor.user_id)
    return {question_key(row) for row in rows}


async def resolve_question_candidates(db, actor, course_id, plan, *, include_support=False):
    """接收 build_practice_needs 的结果，按知识点返回候选集。"""
    if actor.role != "student" or plan.get("student_id") != str(actor.user_id):
        fail("SCOPE_DENIED", 403)
    version = plan.get("profile_version_id")
    if not isinstance(version, str) or not version.strip() or version == "none":
        fail("PROFILE_VERSION_REQUIRED", 409)
    if plan.get("schema") != "practice-needs-v1":
        raise ValueError("练习需求版本不匹配")
    if plan["decision"] == "insufficient_evidence":
        return {}
    if plan["decision"] != "recommend":
        raise ValueError("推荐决策无效")

    # 逐知识点复用原有权限、版本、撤回、作答次数及时间窗口检查。
    groups = {}
    bindings = set()
    for need in plan["needs"]:
        code = need["concept_id"]
        if need["strategy"] == "insufficient_evidence":
            continue
        point = need.get("knowledge_point_id")
        if need.get("v2") and not point:
            groups[code] = (need, [])
            continue
        items = await ri.live_matches(db, actor, course_id, [code], version, lock=True, point_id=point)
        groups[code] = (need, items)
        bindings.update(item["binding_id"] for item in items)
    if not bindings:
        return {code: [] for code in groups}

    approved = await _approved(db, actor, course_id, bindings)
    completed = await _completed(db, actor, course_id) if approved else set()
    result = {}
    for code, (need, items) in groups.items():
        resources = []
        for item in items:
            row = approved.get(item["binding_id"])
            if not row or not isinstance(row["questions"], list):
                continue
            if any(str(row[k]) != item[k] for k in ("resource_version_id", "publication_event_id")):
                continue
            resources.append(dict(item, questions=row["questions"], difficulty=row["difficulty"]))
        result[code] = match_questions(need, resources, completed, include_support=include_support)
    return result


async def _source_types(db, profile, plan):
    # 仅使用当前画像仍有效的记录，按知识点区分混合题型作业。
    records, live = await ri.evidence_scope(db, profile)
    if set(live) != {str(e["evidence_id"]) for e in profile["evidence_manifest"]}:
        fail("STALE_EVIDENCE", 409)
    rows = await b.rows(db, """
        SELECT e.id, kp.code, q->>'type' AS kind, q->>'item_id' AS item_id,
               s.id AS submission_id, a.binding_id, g.id AS grade_id
        FROM ea.evidence_event e
        JOIN ea.knowledge_point kp ON kp.id=e.knowledge_point_id
        LEFT JOIN ea.grade_revision g ON g.id=e.grade_revision_id
        LEFT JOIN ea.submission s ON s.id=g.submission_id
        LEFT JOIN ea.attempt a ON a.id=s.attempt_id
        LEFT JOIN ea.resource_version v ON v.id=a.resource_version_id
        LEFT JOIN LATERAL jsonb_array_elements(v.content->'questions') q
          ON q->'knowledge_point_ids' @> jsonb_build_array(e.knowledge_point_id)
          AND EXISTS (SELECT 1 FROM jsonb_array_elements(s.answer_snapshot->'answers') ans
                      WHERE ans->>'item_id'=q->>'item_id')
        WHERE e.org_id=:org AND e.course_id=:course AND e.student_id=:student
          AND e.id=ANY(CAST(:ids AS uuid[]))
    """, org=profile["org_id"], course=profile["course_id"], student=profile["student_id"],
        ids=list(live))
    # Validate the original submitted question above, then compare its current formal ID.
    # Do not rebind a previously issued assignment or rewrite an immutable source.
    catalog = await b.course_knowledge_points(db, profile["org_id"], profile["course_id"])
    live = {eid: catalog.resolve_id(point) for eid, point in live.items()}
    observed = {}
    for row in rows:
        row['code'] = catalog.resolve_code(row['code'])
        observed.setdefault((row["code"], str(row["id"])), set()).add(row["kind"])
    types = {}
    for need in plan["needs"]:
        code = need["concept_id"]
        if need.get("v2"):
            # 混合作业中，同一证据可能对应多个题，必须逐题核对。
            sources = [r for r in rows if r['code'] == code and str(r['id']) in need['event_ids']
                       and r['kind'] and r['grade_id'] and live.get(str(r['id'])) == need.get('knowledge_point_id')]
            if {str(r['id']) for r in sources} != set(need['event_ids']):
                fail("UNMAPPED_EVIDENCE", 409)
            for issue in need['recent_errors']:
                if not any(str(r['id']) == issue['event_id'] and r['item_id'] == issue['item_id']
                           and r['kind'] == issue['question_type']
                           and live[issue['event_id']] == issue['knowledge_point_id']
                           and all(not issue[k] or str(r[k]) == issue[k]
                                   for k in ('submission_id','binding_id','grade_id')) for r in sources):
                    fail("UNMAPPED_EVIDENCE", 409)
            # A progression claim may depend on several rounds. Keep all validated
            # references, independent of when a teacher last revised the grades.
        for rid in need["evidence_ids"]:
            kinds = {kind for eid in records.get(rid, ()) for kind in observed.get((code, eid), ())}
            if not kinds:
                fail("UNMAPPED_EVIDENCE", 409)
            # 同一知识点有多种原题型时，保留未知。
            if len(kinds) == 1:
                types[code, rid] = next(iter(kinds))
    return types


async def resolve_practice_sequence(db, actor, course_id, plan):
    """供正式 B 导入时调用，仅接收服务端构造的需求。"""
    if plan.get("student_id") != str(actor.user_id):
        fail("SCOPE_DENIED", 403)
    profile = await ri.current_profile(db, actor, course_id, actor.user_id)
    if not profile or str(profile["id"]) != plan.get("profile_version_id"):
        fail("STALE_PROFILE", 409)
    types = await _source_types(db, profile, plan)
    candidates = await resolve_question_candidates(db, actor, course_id, plan, include_support=True)
    return build_practice_sequence(plan, candidates, source_types=types)
