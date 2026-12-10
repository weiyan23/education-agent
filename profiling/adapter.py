"""Local DTO helpers; structural validation is not authentication or source verification.

HTTP authorization, trusted event ingestion and database profile-version binding
are not supplied by this module. Callers must enforce those boundaries separately.
"""
from copy import deepcopy
from typing import Any
from .evidence import is_evidence_active
from .events import validate_learning_event, filter_events_for_student
from .run_store import fingerprint


# 校验画像归属，防止跨学生或跨课程导出。
def _scope(profile, student_id, course_id=None):
    if not isinstance(profile, dict) or profile.get('student_id') != student_id:
        raise ValueError('Profile student_id does not match request')
    if course_id is not None and profile.get('course_id') != course_id:
        raise ValueError('Profile course_id does not match request')
    return profile.get('course_id')


# 判断画像是否为可供下游读取的完整激活版本。
def _ready(profile):
    return (profile.get('is_active', True) is True and profile.get('status') == 'completed'
            and not profile.get('failed_steps') and profile.get('access_status') != 'revoked')


# 使用推荐上下文校验器复核画像的证据、观察与汇总结构。
def _validate_current_profile(profile, student_id):
    # This catalog supplies definitions only, for the existing evidence contract;
    # it is not a substitute for the real course/catalog at recommendation time.
    from recommendation.context import prepare_context
    concepts = profile.get('concepts')
    if not isinstance(concepts, dict):
        raise ValueError('Missing profile concept definitions')
    try:
        prepare_context({'version': 'dto-structure-only', 'concepts': concepts},
                        student_id=student_id, allowed_concept_ids=list(concepts), profile=profile)
    except KeyError as exc:
        raise ValueError(f'Incomplete profile evidence field: {exc.args[0]}') from None


# 从模型观察中整理可回查的明确问题，不把 Unknown 伪装成问题结论。
def _exposed_issues(profile):
    evidence = {
        row.get('record_id'): row
        for row in profile.get('evidence', [])
        if isinstance(row, dict) and row.get('record_id')
    }
    issues = []
    for observation in profile.get('observations', []):
        if not isinstance(observation, dict) or observation.get('status') != 'Bad':
            continue
        row = evidence.get(observation.get('evidence_id'), {})
        submission = row.get('submission') if isinstance(row.get('submission'), dict) else {}
        item = {
            'evidence_id': row.get('evidence_id') or observation.get('evidence_id'),
            'record_id': observation.get('evidence_id'),
            'submission_id': submission.get('submission_id'),
            'problem_id': row.get('problem_id'),
            'concept_code': observation.get('concept_id'),
            'status': observation.get('status'),
            'description': observation.get('description'),
            'effective_grade': deepcopy(row.get('effective_grade')),
            'model_id': observation.get('model_id') or profile.get('model_id'),
            'prompt_version': profile.get('prompt_version'),
        }
        issues.append(item)
    return issues


# 导出完整本地画像，同时明确本地结构校验不等于数据库授权。
def export_profile_for_recommendation(profile, student_id, course_id=None):
    """Export a complete local profile, without claiming DB-version authorization."""
    bound_course = _scope(profile, student_id, course_id)
    if not _ready(profile):
        return {
            'status': profile.get('status', 'unverified'),
            'is_eligible_for_recommendation': False,
            'reason': '画像未完成、已失效或课程访问已撤销，不能作为当前推荐依据',
            'student_id': student_id,
            'profile': None
        }
    _validate_current_profile(profile, student_id)
    # Preserve evidence and observations so the original prepare_context can
    # validate this export. The fingerprint is not a database profile_version_id.
    result = deepcopy(profile)
    result.pop('evidence_history', None)
    result.update({
        'status': 'completed',
        'is_eligible_for_recommendation': True,
        'course_id': bound_course,
        'profile_fingerprint': fingerprint(profile),
        'revisions_count': len(profile.get('revisions', [])),
        'active_evidence_count': len(profile['evidence']),
        'integrity_verified': False,
        'source_verification_status': 'unverified_local_input',
        'validation_scope': 'structure_and_evidence_binding_only',
        'exposed_issues': _exposed_issues(result),
    })
    return result


# 导出评估所需的当前有效证据和限定范围内的事件轨迹。
def export_evidence_for_evaluation(profile, events=None, student_id=None, course_id=None):
    """Export scoped citations; source authenticity remains explicitly unverified."""
    if not isinstance(profile, dict):
        raise ValueError('Profile must be a dictionary')
    target_sid = student_id or profile.get('student_id')
    bound_course = _scope(profile, target_sid, course_id)
    if not _ready(profile):
        raise ValueError('Evaluation requires a complete active profile')
    _validate_current_profile(profile, target_sid)
    if events is not None and not isinstance(events, list):
        raise ValueError('Events must be a list')
    for event in events or []:
        validate_learning_event(event)
        if (event['student_id'] != target_sid or not bound_course
                or event['course_id'] != bound_course):
            raise ValueError('Evaluation event belongs to another student or course')
        declared = [event.get('data_source'), event.get('origin'),
                    event['provenance'].get('data_source'), event['provenance'].get('origin')]
        if event.get('is_synthetic') or any(v in ('test_fixture', 'synthetic_demo_data') for v in declared):
            raise ValueError('Synthetic events cannot join a real profile export')

    active_evidences = []
    for e in profile.get('evidence', []):
        if is_evidence_active(e):
            active_evidences.append({
                'record_id': e.get('record_id'),
                'problem_id': e.get('problem_id'),
                'evidence_origin': e.get('evidence_origin'),
                'evidence_kind': e.get('evidence_kind', 'code_submission'),
                'effective_grade': deepcopy(e.get('effective_grade')),
                'source_hash': e.get('source', {}).get('sha256') if isinstance(e.get('source'), dict) else None,
                'received_at': e.get('submission', {}).get('received_at') if isinstance(e.get('submission'), dict) else None
            })

    return {
        'student_id': target_sid,
        'profile_version_count': len(profile.get('revisions', [])),
        'active_evidence_count': len(active_evidences),
        'active_evidences': active_evidences,
        'events_trace': filter_events_for_student(events or [], target_sid, bound_course),
        'integrity_verified': False,
        'source_verification_status': 'unverified_local_input',
        'validation_scope': 'structure_and_evidence_binding_only',
        'limitations': '已校验范围、结构与事件内容哈希；尚未核验权威来源或接入真实事件认证。'
    }


# 将完整画像转换为学生端 S08 页面使用的知识点卡片。
def get_learning_state_for_s08(profile, student_id, course_id):
    """Format data for Student Learning State Page (S08)."""
    if not isinstance(profile, dict) or profile.get('student_id') != student_id:
        return {'status': 'error', 'message': '未找到当前学生的有效画像'}
    _scope(profile, student_id, course_id)
    if not _ready(profile):
        return {'student_id': student_id, 'course_id': course_id, 'is_active': False,
                'profile_status': profile.get('status', 'unverified'), 'concept_cards': []}
    _validate_current_profile(profile, student_id)

    concepts_catalog = profile.get('concepts', {})
    summaries = profile.get('summaries', {})
    evidence_lookup = {e['record_id']: e for e in profile.get('evidence', []) if 'record_id' in e}

    concept_cards = []
    for cid, cname in concepts_catalog.items():
        summary = summaries.get(cid)
        if not summary:
            concept_cards.append({
                'concept_id': cid,
                'concept_name': cname,
                'status': 'no_observation',
                'status_label': '无观察记录',
                'evaluation': '本课程目前尚无该知识点的评测证据。',
                'evidence_drawer': []
            })
            continue

        counts = summary.get('counts', {})
        # Counts describe observations; they do not vote on overall mastery.
        status_tag = 'observed'
        label = '有观察记录'

        drawer_items = []
        for eid in summary.get('evidence_ids', []):
            ev = evidence_lookup.get(eid)
            if ev:
                drawer_items.append({
                    'record_id': eid,
                    'problem_id': ev.get('problem_id'),
                    'evidence_kind': ev.get('evidence_kind', 'code_submission'),
                    'received_at': ev.get('submission', {}).get('received_at'),
                    'grade_summary': (ev.get('effective_grade') or {}).get('score')
                })

        concept_cards.append({
            'concept_id': cid,
            'concept_name': cname,
            'status': status_tag,
            'status_label': label,
            'evaluation': summary.get('evaluation', ''),
            'counts': counts,
            'evidence_drawer': drawer_items
        })

    return {
        'student_id': student_id,
        'course_id': course_id,
        'is_active': profile.get('is_active', True),
        'profile_status': profile.get('status', 'completed'),
        'model_id': profile.get('model_id'),
        'concept_cards': concept_cards
    }


# 仅对调用方已经授权的学生名单生成教师端 T11 汇总。
def get_class_learning_summary_for_t11(profiles_map, teacher_class_id, authorized_student_ids):
    """Format a roster already authorized by the caller; this is not an auth API."""
    roster_summaries = []
    for sid in authorized_student_ids:
        p = profiles_map.get(sid)
        if not p:
            roster_summaries.append({
                'student_id': sid,
                'class_id': teacher_class_id,
                'status': 'no_profile',
                'active_concepts_count': 0
            })
            continue
        _scope(p, sid)
        if not _ready(p):
            roster_summaries.append({'student_id': sid, 'class_id': teacher_class_id,
                                     'status': p.get('status', 'unverified'), 'is_active': False})
            continue
        _validate_current_profile(p, sid)

        summaries = p.get('summaries', {})
        roster_summaries.append({
            'student_id': sid,
            'class_id': teacher_class_id,
            'status': p.get('status', 'completed'),
            'is_active': p.get('is_active', True),
            'observed_concepts_count': len(summaries),
            'good_count': sum(1 for s in summaries.values() if s.get('counts', {}).get('Good', 0) > 0),
            'bad_count': sum(1 for s in summaries.values() if s.get('counts', {}).get('Bad', 0) > 0),
            'unknown_count': sum(1 for s in summaries.values() if s.get('counts', {}).get('Unknown', 0) > 0)
        })

    return {
        'class_id': teacher_class_id,
        'total_authorized_students': len(authorized_student_ids),
        'roster': roster_summaries
    }


# 将本地版本记录还原为统一画像 DTO，对外只暴露 profile_version_id。
def _hydrate_snapshot_from_version(version_record: dict[str, Any]) -> dict[str, Any]:
    """将持久化版本记录中的画像快照还原为适配器可直接消费的标准字典。"""
    snap = deepcopy(version_record.get('profile_snapshot') or {})
    snap.pop('version_id', None)
    snap['profile_version_id'] = version_record['version_id']
    snap['version'] = version_record['version']
    snap['previous_version_id'] = version_record.get('previous_version_id')
    snap['status'] = 'completed' if version_record['status'] == 'active' else version_record['status']
    snap['is_active'] = version_record['status'] == 'active' and bool(version_record.get('is_current'))
    return snap


# 从画像版本仓库导出最新完整 research_prototype，其他画像类型明确阻断。
def export_profile_for_recommendation_from_store(
    store,
    student_id: str,
    course_id: str,
    *,
    org_id: str = 'default',
) -> dict[str, Any]:
    """从持久化仓库读取当前有效画像并向推荐模块 C 交付；若处于失效待重建态则强制阻断。"""
    latest = store.get_latest_version(org_id, course_id, student_id)
    if latest is None:
        return {
            'status': 'no_profile',
            'is_eligible_for_recommendation': False,
            'reason': '当前课程尚未建立学生画像版本',
            'student_id': student_id,
            'course_id': course_id,
            'profile': None,
        }
    if latest['status'] == 'invalidated' or not latest.get('is_current'):
        inv = latest.get('invalidation') or {}
        return {
            'status': 'invalidated',
            'is_eligible_for_recommendation': False,
            'reason': inv.get('reason') or '画像因改分或撤权已显式失效，需等待重建完成',
            'student_id': student_id,
            'course_id': course_id,
            'profile_version_id': latest['version_id'],
            'version': latest['version'],
            'profile': None,
        }

    if latest.get('method_kind') != 'research_prototype':
        return {
            'status': 'research_profile_required',
            'is_eligible_for_recommendation': False,
            'reason': '当前最新版本仅为规则统计，尚未生成完整研究画像',
            'student_id': student_id,
            'course_id': course_id,
            'profile_version_id': latest['version_id'],
            'version': latest['version'],
            'method_kind': latest.get('method_kind'),
            'profile': None,
        }

    delivered = export_profile_for_recommendation(_hydrate_snapshot_from_version(latest), student_id, course_id=course_id)
    delivered['profile_version_id'] = latest['version_id']
    delivered['version'] = latest['version']
    delivered['profile_sha256'] = latest['profile_sha256']
    delivered['method_kind'] = latest['method_kind']
    delivered['capability_status'] = latest['capability_status']
    delivered['provenance'] = latest['provenance']
    delivered['states'] = deepcopy(latest['states'])
    return delivered


# 从版本仓库导出评估证据并剔除非当前有效记录。
def export_evidence_for_evaluation_from_store(
    store,
    student_id: str,
    course_id: str,
    *,
    org_id: str = 'default',
    provenance_filter: str | None = None,
) -> dict[str, Any]:
    """从持久化仓库向评估模块 D 交付纯净有效证据集合与版本审计摘要。"""
    versions = store.list_versions(org_id, course_id, student_id)
    if not versions:
        raise ValueError('Evaluation requires a complete active profile')
    latest = versions[-1]
    profile = _hydrate_snapshot_from_version(latest)
    profile['revisions'] = versions
    exported = export_evidence_for_evaluation(profile, student_id=student_id, course_id=course_id)
    active_record_ids = {e['record_id'] for e in store.get_active_evidences(
        org_id, course_id, student_id, provenance_filter=provenance_filter
    )}
    exported['active_evidences'] = [
        item for item in exported['active_evidences'] if item['record_id'] in active_record_ids
    ]
    exported['active_evidence_count'] = len(exported['active_evidences'])
    exported['course_id'] = course_id
    exported['latest_version'] = latest['version']
    exported['latest_status'] = latest['status']
    return exported


# 从画像仓库读取 S08 学习状态，并统一输出 profile_version_id。
def get_learning_state_for_s08_from_store(
    store,
    student_id: str,
    course_id: str,
    *,
    org_id: str = 'default',
) -> dict[str, Any]:
    """从持久化仓库为前端 S08 页面生成学习状态与版本元数据。"""
    latest = store.get_latest_version(org_id, course_id, student_id)
    if latest is None:
        return {
            'student_id': student_id,
            'course_id': course_id,
            'version': 0,
            'is_active': False,
            'profile_status': 'not_started',
            'concept_cards': [],
        }
    view = get_learning_state_for_s08(_hydrate_snapshot_from_version(latest), student_id, course_id)
    view['profile_version_id'] = latest['version_id']
    view['version'] = latest['version']
    view['method_kind'] = latest['method_kind']
    view['capability_status'] = latest['capability_status']
    view['states'] = deepcopy(latest['states']) if view['is_active'] else {}
    return view


# 从版本仓库按授权名单加载画像并生成 T11 汇总。
def get_class_learning_summary_for_t11_from_store(
    store,
    teacher_class_id: str,
    authorized_student_ids: list[str],
    course_id: str,
    *,
    org_id: str = 'default',
) -> dict[str, Any]:
    """从持久化仓库为前端 T11 页面按授权班级范围聚合学生画像概览。"""
    profiles_map: dict[str, dict[str, Any]] = {}
    for sid in authorized_student_ids:
        latest = store.get_latest_version(org_id, course_id, sid)
        if latest is not None:
            profiles_map[sid] = _hydrate_snapshot_from_version(latest)
    return get_class_learning_summary_for_t11(profiles_map, teacher_class_id, authorized_student_ids)
