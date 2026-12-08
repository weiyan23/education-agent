"""正式 B 执行边界；模型入口不直接访问业务数据库。"""
from profiling.run_store import fingerprint
from recommendation.context import GRADE_PROFILE_KIND, prepare_context
from recommendation_input import load_frozen_json
from research_adapter import AdapterError, JobContext, PaidAuthorization, Principal, Snapshot


# 从冻结引用重新构造推荐上下文，只将本次任务授权交给正式 B 适配器。
def execute_b(task, course_codes, input_store, adapter, max_calls):
    refs = task['input_refs']
    catalog = load_frozen_json(input_store, refs['catalog_sha256'])
    profile = load_frozen_json(input_store, refs['profile_sha256'])
    student = str(refs['student_id'])
    allowed = tuple(refs['allowed_concept_ids'])
    goals = tuple(refs['goal_concept_ids'])
    requirements = tuple(refs['requirements'])
    context = prepare_context(catalog, student_id=student, profile=profile, allowed_concept_ids=allowed,
                              goal_concept_ids=goals, requirements=requirements)
    if fingerprint(context) != refs['context_sha256']:
        raise AdapterError('FROZEN_INPUT_MISMATCH')
    source = 'real_student' if refs['provenance'] == 'real' else 'test_fixture'
    if (refs['provenance'] == 'demo' and refs.get('demo_grade_authorized') is True
            and profile.get('profile_kind') == GRADE_PROFILE_KIND):
        source = 'demo_grade'
    snapshot = Snapshot(student, catalog, allowed, source, profile=profile,
                        goal_concept_ids=goals, requirements=requirements)
    actor = Principal(str(task['requested_by']), str(task['course_id']), frozenset([student]),
                      frozenset(course_codes), frozenset(['recommend']))
    job_id = str(task['id'])
    job = JobContext(job_id, job_id, task['execution_epoch'], refs['version'])
    authorization = PaidAuthorization(job_id, actor.actor_id, job_id, 'recommend',
        adapter.input_fingerprint('recommend', actor, snapshot, job, max_calls), max_calls, task['lease_until'])
    result = adapter.run('recommend', actor, snapshot, job, mode='execute', max_calls=max_calls,
                         authorization=authorization)
    if result.status not in {'recommended', 'insufficient_evidence'}:
        raise AdapterError(result.error_code or 'RECOMMENDATION_FAILED')
    return result
