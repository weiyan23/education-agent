"""正式 B 的状态投影、学生任务权限和只交回产物的恢复命令。"""
import os
from src.education import business as b
from src.education.security import fail, require_course


_STATUS_REASONS = {
    'not_started': '当前画像尚未登记研究推荐任务。',
    'queued': '研究推荐已登记，正在等待后台领取。',
    'running': '研究推荐正在生成，完成后会自动交回学习建议。',
    'handoff_pending': '研究结果已经生成，但尚未安全交回业务端。',
    'succeeded': '研究推荐已经完成，可以查看本次学习建议。',
    'failed': '本次研究推荐未完成，可以保留课程学习记录并等待新的任务。',
    'cancelled': '本次研究推荐已取消，迟到的执行结果不会生效。',
}

_SAFE_FAILURE_REASONS = {
    'STALE_PROFILE': '任务绑定的画像已经不是当前版本，本次结果不会生效。',
    'STALE_EVIDENCE': '任务依据的学习证据已经变化，本次结果不会生效。',
    'CONTEXT_REVOKED': '任务使用的课程范围已经变化，本次结果不会生效。',
    'POLICY_BUDGET_EXCEEDED': '课程研究预算已经变化，本次任务未继续执行。',
    'JOB_OUTCOME_UNKNOWN': '执行结果目前无法确认，系统不会自动重复调用模型。',
}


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


# 将内部任务状态转换成学生可理解的研究阶段，不暴露模型输入或执行日志。
def _student_state(task, recovery):
    if (task['status'] == 'running'
            and (task.get('error_code') == 'HANDOFF_PENDING' or recovery == 'handoff_ready')):
        return 'handoff_pending'
    return task['status']


# 根据研究阶段和稳定错误码生成安全说明，不把异常堆栈或供应商信息返回前端。
def _student_reason(state, error_code, can_recover):
    if state == 'handoff_pending' and can_recover:
        return '研究结果已经生成，可以使用恢复操作把同一份结果交回业务端。'
    if state == 'failed' and error_code in _SAFE_FAILURE_REASONS:
        return _SAFE_FAILURE_REASONS[error_code]
    return _STATUS_REASONS[state]


# 构造没有关联任务时的完整状态响应，统一无画像和待登记两种分支。
def _empty_status(course, student, profile=None):
    profile_id = str(profile['id']) if profile else None
    return {
        'course_id': course, 'student_id': student, 'profile_version_id': profile_id,
        'profile_version': profile['version'] if profile else 0, 'state': 'not_started',
        'task_id': None, 'task_status': None, 'recommendation_version_id': None,
        'execution_epoch': 0, 'error_code': None, 'can_cancel': False,
        'can_recover': False, 'recovery_state': 'none',
        'reason': _STATUS_REASONS['not_started'] if profile else '尚无可用于研究推荐的画像版本。',
        'updated_at': None, 'etag': b.etag(0),
    }


# 读取当前画像对应的最近正式 B 任务，投影为学生页面所需的最小状态。
async def student_status(db, actor, course, student):
    if actor.role != 'student' or actor.user_id != student:
        fail('SCOPE_DENIED', 403)
    await require_course(db, actor, course, student_id=student)
    profile = await b.one(db, """SELECT id,version FROM ea.profile_version
        WHERE org_id=:org AND course_id=:course AND student_id=:student
        ORDER BY version DESC LIMIT 1""", org=actor.org_id, course=course, student=student)
    if not profile:
        return _empty_status(course, student)
    task = await b.one(db, """SELECT *,lease_until<=clock_timestamp() AS lease_expired
        FROM ea.task_run WHERE org_id=:org AND course_id=:course AND requested_by=:actor
          AND operation='recommend' AND input_refs->>'student_id'=:student
          AND input_refs->>'profile_version_id'=:profile
        ORDER BY created_at DESC,id DESC LIMIT 1""", org=actor.org_id, course=course,
        actor=actor.principal_id, student=str(student), profile=str(profile['id']))
    if not task:
        return _empty_status(course, student, profile)
    recovery = recovery_state(task)
    can_recover = recovery == 'handoff_ready'
    state = _student_state(task, recovery)
    result_refs = task.get('result_refs') or {}
    return b.clean({
        'course_id': course, 'student_id': student,
        'profile_version_id': str(profile['id']), 'profile_version': profile['version'],
        'state': state, 'task_id': str(task['id']), 'task_status': task['status'],
        'recommendation_version_id': result_refs.get('recommendation_version_id'),
        'execution_epoch': task['execution_epoch'], 'error_code': task.get('error_code'),
        'can_cancel': task['status'] in {'queued', 'running'}, 'can_recover': can_recover,
        'recovery_state': recovery,
        'reason': _student_reason(state, task.get('error_code'), can_recover),
        'updated_at': task['updated_at'], 'etag': b.etag(task['execution_epoch']),
    })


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
    from src.education import recommendation_import as ri

    return await ri.import_result(db, owner, current['course_id'], current['input_refs']['student_id'],
                                  current['id'], worker=True, commit=False)
