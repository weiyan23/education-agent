"""Bind a research recommendation context to an explicit product profile version.

The backend must authorize access and load the latest profile row before calling
this function. Both row and profile must come from trusted server-side storage.
This module does not read the database or invoke a model.
"""
import json
import re
from pathlib import Path
from copy import deepcopy
from urllib.parse import urlencode

from profiling.run_store import atomic_json, fingerprint
from recommendation.comparison import validate_decision
from recommendation.context import GRADE_PROFILE_KIND, prepare_context
from research_adapter import AdapterError


def prepare_versioned_context(
    catalog,
    profile,
    current_profile_row,
    *,
    org_id,
    course_id,
    student_id,
    expected_profile_id,
    expected_version,
    allowed_concept_ids,
    goal_concept_ids=(),
    requirements=(),
):
    """Validate a current product version and its linked research profile.

    current_profile_row is the latest row for this org/course/student, loaded by
    an authorized backend reader. profile is the research artifact linked to that
    exact row. The storage format/link is owned by the profile integration.
    Call again with freshly read state before importing a recommendation result.
    """
    row = current_profile_row
    if row is None:
        raise AdapterError("PROFILE_NOT_AVAILABLE")
    if (row["org_id"], row["course_id"], row["student_id"]) != (
        org_id, course_id, student_id
    ):
        raise AdapterError("PROFILE_SCOPE_MISMATCH")
    if (
        not expected_profile_id
        or type(expected_version) is not int
        or expected_version < 1
        or str(row["id"]) != str(expected_profile_id)
        or row["version"] != expected_version
    ):
        raise AdapterError("STALE_PROFILE")
    if not isinstance(profile, dict) or profile.get("status") != "completed":
        raise AdapterError("INCOMPLETE_PROFILE")
    if profile.get('profile_kind') == GRADE_PROFILE_KIND:
        if (row['method_kind'] != 'rule_statistics' or row['method_version'] != 'effective-grade-statistics-v1'
                or profile.get('profile_version_id') != str(row['id'])
                or profile.get('course_id') != str(course_id)):
            raise AdapterError('INVALID_CURRENT_PROFILE')
    elif row["method_kind"] != "research_prototype":
        raise AdapterError("RESEARCH_PROFILE_REQUIRED")
    elif row["capability_status"] not in {"connected", "unvalidated"}:
        raise AdapterError("PROFILE_NOT_AVAILABLE")
    if row["provenance"] not in {"real", "demo", "manual_example", "simulated", "mixed"}:
        raise AdapterError("INVALID_PROFILE_PROVENANCE")

    # Freeze the same payload that is validated and fingerprinted.
    profile_snapshot = deepcopy(profile)
    try:
        context = prepare_context(
            catalog,
            student_id=str(student_id),
            allowed_concept_ids=allowed_concept_ids,
            goal_concept_ids=goal_concept_ids,
            requirements=requirements,
            profile=profile_snapshot,
        )
    except ValueError as exc:
        raise AdapterError("INVALID_RESEARCH_PROFILE_CONTEXT") from exc

    return {
        "profile_ref": {
            "org_id": org_id,
            "course_id": course_id,
            "student_id": student_id,
            "profile_version_id": str(row["id"]),
            "version": row["version"],
            "method_version": row["method_version"],
            "capability_status": row["capability_status"],
            "provenance": row["provenance"],
            "profile_sha256": fingerprint(profile_snapshot),
        },
        "context": context,
    }

def exercise_lookup_path(prepared, report):
    """Build the authenticated lookup for a trusted B artifact and its frozen input."""
    context = prepared["context"]
    ref = prepared["profile_ref"]
    if (report.get("schema") != "recommendation-round-v1"
            or report.get("strategy") != "B" or report.get("execution_status") != "completed"
            or report.get("decision_kind") != "model_inference"
            or report.get("student_id") != context["student_id"]
            or str(ref["student_id"]) != context["student_id"]
            or report.get("context_sha256") != fingerprint(context)):
        raise AdapterError("RECOMMENDATION_CONTEXT_MISMATCH")
    decision = report.get("decision")
    validate_decision(context, decision)
    if decision["decision"] == report.get("status") == "insufficient_evidence":
        return None
    if decision["decision"] != "recommend" or report.get("status") != "recommended":
        raise AdapterError("INVALID_RECOMMENDATION_STATUS")
    query = urlencode([("concept_id", code) for code in decision["concept_ids"]]
                      + [("profile_version_id", ref["profile_version_id"])])
    return f"/courses/{ref['course_id']}/recommendation-exercises?{query}"


# 所有服务端配置相对 Demo 根目录解析，避免 API 与 worker 启动目录不同。
def demo_path(value):
    return (Path(__file__).resolve().parents[1] / Path(value).expanduser()).resolve()


# 从私有目录读取内容寻址的研究产物；缺失文件、错误类型和哈希变化分别报错。
def load_frozen_json(store, digest):
    if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
        raise AdapterError('PROFILE_ARTIFACT_REQUIRED')
    path = demo_path(store) / (digest + '.json')
    try:
        if path.resolve() != path or not path.is_file() or path.stat().st_size > 8_000_000:
            raise AdapterError('INPUT_ARTIFACT_UNAVAILABLE')
        value = json.loads(path.read_bytes())
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise AdapterError('INPUT_ARTIFACT_UNAVAILABLE') from exc
    if not isinstance(value, dict) or fingerprint(value) != digest:
        raise AdapterError('INPUT_HASH_MISMATCH')
    return value


def freeze_grade_registration(store, row, concepts, evidence):
    """Bind server-selected, score-only evidence to the grading profile version."""
    if not evidence or not concepts:
        raise AdapterError('NO_EFFECTIVE_GRADE_EVIDENCE')
    catalog = {'version': 'course-grade-observations-v1', 'concepts': concepts}
    profile = {'profile_kind': GRADE_PROFILE_KIND, 'status': 'completed',
               'student_id': str(row['student_id']), 'course_id': str(row['course_id']),
               'profile_version_id': str(row['id']), 'concepts': concepts, 'evidence': evidence}
    allowed = sorted(concepts)
    requirements = ['作业总分只描述已生效的学习证据，不能推断单个知识点的掌握程度。']
    if any(row.get('item_scores') for row in evidence):
        requirements.append('依据题目绑定的知识点解释逐题得分，区分单知识点和共同考查的题目。单次评分不足以直接判定掌握状态。')
    prepared = prepare_versioned_context(
        catalog, profile, row, org_id=row['org_id'], course_id=row['course_id'], student_id=row['student_id'],
        expected_profile_id=str(row['id']), expected_version=row['version'], allowed_concept_ids=allowed,
        requirements=requirements,
    )
    profile_hash = prepared['profile_ref']['profile_sha256']
    catalog_hash = fingerprint(catalog)
    for digest, value in ((catalog_hash, catalog), (profile_hash, profile)):
        atomic_json(store / (digest + '.json'), value)
    return {**prepared['profile_ref'], 'catalog_sha256': catalog_hash, 'catalog_version': catalog['version'],
            'allowed_concept_ids': allowed, 'goal_concept_ids': [], 'requirements': requirements,
            'context_sha256': fingerprint(prepared['context'])}


# 将数据库画像版本、课程范围及执行要求绑定到同一份可复验快照。
def freeze_registration(store, row, course_codes):
    source = row['research_fields'].get('recommendation_input')
    if not isinstance(source, dict):
        raise AdapterError('PROFILE_ARTIFACT_REQUIRED')
    profile = load_frozen_json(store, source.get('profile_sha256'))
    catalog = load_frozen_json(store, source.get('catalog_sha256'))
    if (str(profile.get('course_id')) != str(row['course_id'])
            or profile.get('is_active', True) is not True
            or profile.get('access_status') == 'revoked'
            or profile.get('is_eligible_for_recommendation', True) is not True):
        raise AdapterError('INVALID_CURRENT_PROFILE')
    concepts = catalog.get('concepts')
    if not isinstance(concepts, dict):
        raise AdapterError('INVALID_RESEARCH_PROFILE_CONTEXT')
    allowed = sorted(set(course_codes).intersection(concepts))
    if not allowed:
        raise AdapterError('EMPTY_RECOMMENDATION_SCOPE')
    goals = source.get('goal_concept_ids', [])
    requirements = source.get('requirements', [])
    if not all(isinstance(v, list) and all(isinstance(i, str) and i.strip() for i in v)
               for v in (goals, requirements)):
        raise AdapterError('INVALID_RECOMMENDATION_OPTIONS')
    result = prepare_versioned_context(catalog, profile, row, org_id=row['org_id'], course_id=row['course_id'],
        student_id=row['student_id'], expected_profile_id=str(row['id']), expected_version=row['version'],
        allowed_concept_ids=allowed, goal_concept_ids=goals, requirements=requirements)
    mapped = {entry.get('record_id', entry['evidence_id']) for entry in row['evidence_manifest']}
    if any(e['record_id'] not in mapped for e in profile['evidence']):
        raise AdapterError('UNMAPPED_EVIDENCE')
    return {**result['profile_ref'], 'catalog_sha256':source['catalog_sha256'], 'catalog_version':catalog['version'],
            'allowed_concept_ids':allowed, 'goal_concept_ids':deepcopy(goals), 'requirements':deepcopy(requirements),
            'context_sha256':fingerprint(result['context'])}
