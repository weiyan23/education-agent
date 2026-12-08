"""正式 B 的状态投影、学生任务权限和只交回产物的恢复命令。"""
import os
from src.education import business as b
from src.education import recommendation_import as ri
from src.education.security import fail, require_course


# 仅允许仍有课程访问权限的学生操作本人登记的推荐任务。
async def require_student_owner(db, actor, task):
    if (actor.role != 'student' or task['operation'] != 'recommend'
            or str(task['requested_by']) != str(actor.principal_id)
            or task['input_refs'].get('student_id') != actor.user_id):
        fail('SCOPE_DENIED', 403)
    await require_course(db, actor, task['course_id'], student_id=actor.user_id)


# 租约结束后，分别报告存储故障、结果未知与已有封存结果。
def recovery_state(task):
    if (task['status'] != 'running' or not task['input_refs'].get('budget_limit')
            or task['execution_epoch'] != 0 or not task['lease_expired']):
        return 'none'
    store = os.environ.get('EA_RECOMMENDATION_STORE')
    if not store:
        return 'store_unavailable'
    from recommendation_artifact import completed_result
    from research_adapter import AdapterError
    try:
        sealed = completed_result(store, task, task['requested_by'])
    except AdapterError as exc:
        if exc.code == 'ADAPTER_STORE_UNAVAILABLE':
            return 'store_unavailable'
        return 'outcome_unknown'
    return 'handoff_ready' if sealed else 'outcome_unknown'


# 同一命令事务内重新校验权限、代次和产物；命令回执写入后统一提交。
async def recover(db, task, request, expected_epoch):
    from research_adapter import AdapterError
    from src.education.recommendation_worker import live_inputs
    if task['operation'] != 'recommend' or not task['input_refs'].get('budget_limit'):
        fail('RECOVERY_UNAVAILABLE', 409)
    b.matching(request, b.etag(task['execution_epoch']))
    if expected_epoch != task['execution_epoch']:
        fail('VERSION_CONFLICT', 409)
    if task['status'] != 'running':
        fail('RECOVERY_UNAVAILABLE' if task['status']=='queued' else 'TASK_TERMINAL', 409)
    try:
        owner, _ = await live_inputs(db, task)
    except AdapterError as exc:
        fail(exc.code, 409)
    current = b.must(await b.one(db, 'SELECT *, lease_until<=clock_timestamp() AS lease_expired FROM ea.task_run WHERE id=:id AND org_id=:org FOR UPDATE',
                                 id=task['id'], org=task['org_id']))
    if expected_epoch != current['execution_epoch']:
        fail('VERSION_CONFLICT', 409)
    if current['status'] == 'succeeded':
        return current['result_refs']
    state = recovery_state(current)
    if state == 'store_unavailable':
        fail('ADAPTER_STORE_UNAVAILABLE', 503)
    if state != 'handoff_ready':
        fail('JOB_OUTCOME_UNKNOWN' if state=='outcome_unknown' else 'RECOVERY_UNAVAILABLE', 409)
    return await ri.import_result(db, owner, current['course_id'], current['input_refs']['student_id'],
                                  current['id'], worker=True, commit=False)
