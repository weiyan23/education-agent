"""推荐任务领取、执行与只读产物交回；外部模型运行期间释放业务事务。"""
import asyncio
from decimal import Decimal
from fastapi import HTTPException
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError, TimeoutError as PoolTimeout
from research_adapter import AdapterError, CurrentContext, ResearchAdapter
from recommendation_execution import execute_b
from src.education import business as b
from src.education import recommendation_import as ri
from src.education.security import Actor, require_current_actor

_CLAIM_BASE = """UPDATE ea.task_run SET status='running',attempt_count=attempt_count+1,
    lease_until=now()+interval '15 minutes',updated_at=now()
    WHERE id=:id AND operation='recommend' AND status='queued' AND execution_epoch=0
      AND not_before<=now() AND attempt_count=0 AND attempt_count<max_attempts
      AND input_refs ? 'context_sha256' AND budget_limit<=:budget"""
CLAIM = _CLAIM_BASE + " AND budget_limit>0 RETURNING *"
_OFFLINE_CLAIM = _CLAIM_BASE + """ AND budget_limit=0 AND input_refs->>'provenance'='demo'
    AND idempotency_key LIKE 'auto-profile:%' RETURNING *"""


# 失败只结束当前仍在运行的代次；不会覆盖已提交的取消或成功状态。
async def fail_running(db, task, code):
    await b.execute(db, """UPDATE ea.task_run SET status='failed',error_code=:code,
        completed_at=now(),updated_at=now(),lease_until=NULL WHERE id=:id
        AND operation='recommend' AND status='running' AND execution_epoch=:epoch""",
        code=code, id=task['id'], epoch=task['execution_epoch'])
    await db.commit()


# 在数据库可写时标明已有产物等待交回，让恢复入口立即可用。
async def mark_pending(sessions, task):
    try:
        async with sessions() as db:
            await b.execute(db, """UPDATE ea.task_run SET error_code='HANDOFF_PENDING',
                lease_until=now(),updated_at=now() WHERE id=:id AND status='running'
                AND operation='recommend' AND execution_epoch=:epoch""", id=task['id'], epoch=task['execution_epoch'])
            await db.commit()
    except (DBAPIError, PoolTimeout):
        # 数据库持续离线时由原租约到期触发恢复，保留已经封存的产物。
        return


# 校验真实请求者、冻结输入、当前画像、证据可见性与课程预算。
async def live_inputs(db, task):
    refs = task['input_refs']
    if b.digest(refs) != task['input_hash'] or Decimal(refs.get('budget_limit', '0')) != task['budget_limit']:
        raise AdapterError('FROZEN_INPUT_MISMATCH')
    course, student = task['course_id'], refs['student_id']
    identity = Actor(str(task['requested_by']), student, task['org_id'], 'student', '', '', '', ())
    actor = await require_current_actor(db, identity)
    profile = await ri.current_profile(db, actor, course, student)
    if not profile or ri.profile_blocked(profile) or str(profile['id']) != refs['profile_version_id'] or profile['version'] != refs['version']:
        raise AdapterError('STALE_PROFILE')
    records, live = await ri.evidence_scope(db, profile)
    if any(not ids.issubset(live) for ids in records.values()):
        raise AdapterError('STALE_EVIDENCE')
    rules = await b.current_policy(db, actor, course)
    if task['budget_limit'] > Decimal(str(rules['maximum_task_budget'])):
        raise AdapterError('POLICY_BUDGET_EXCEEDED')
    catalog = await b.course_knowledge_points(db, actor.org_id, course)
    codes = set(catalog.canonical_code_to_id)
    if not set(refs['allowed_concept_ids']) <= codes:
        raise AdapterError('CONTEXT_REVOKED')
    return actor, codes


# 在模型边界重读任务行，拒绝已取消、租约过期或代次变化的任务。
async def active_inputs(db, task):
    actor, codes = await live_inputs(db, task)
    active = await b.one(db, """SELECT id FROM ea.task_run WHERE id=:id AND status='running'
        AND execution_epoch=:epoch AND input_hash=:digest AND lease_until>clock_timestamp() FOR UPDATE""",
        id=task['id'], epoch=task['execution_epoch'], digest=task['input_hash'])
    if not active:
        raise AdapterError('TASK_NO_LONGER_ACTIVE')
    return actor, codes


# 池超时、连接丢失及可重试事务冲突使用新的会话再次交回。
def transient(exc):
    if isinstance(exc, PoolTimeout):
        return True
    state = getattr(exc.orig, 'sqlstate', None) or getattr(exc.orig, 'pgcode', None)
    return (exc.connection_invalidated or (state or '').startswith('08')
            or state in {'40001','40P01','55P03','57P01','57P03'}
            or (not state and isinstance(exc, (OperationalError, InterfaceError))))


# 只重试业务提交；若上一次提交已成功，导入层返回同一回执。
async def deliver_result(sessions, task, storage):
    for attempt in range(2):
        try:
            async with sessions() as db:
                actor, _ = await live_inputs(db, task)
                return await ri.import_result(db, actor, task['course_id'], task['input_refs']['student_id'],
                                              task['id'], worker=True, storage=storage)
        except (DBAPIError, PoolTimeout) as exc:
            if not transient(exc):
                raise
            if attempt:
                raise AdapterError('HANDOFF_PENDING') from exc
            await asyncio.sleep(0.1)


# 对指定任务领取一次；过期任务走产物恢复分支，不重复申请模型额度。
async def run_one(sessions, task_id, budget, max_calls, input_store, storage, env_file,
                  adapter_factory=ResearchAdapter, *, allow_demo_grades=False, offline_targets=None):
    offline = offline_targets is not None
    if offline and (not allow_demo_grades or budget != 0 or env_file is not None or max_calls != 1):
        raise AdapterError('FIXTURE_SCOPE_MISMATCH')
    if (not budget.is_finite() or (not offline and not 0 < budget < 100000000)
            or budget != budget.quantize(Decimal('0.000001')) or max_calls not in (1, 2)):
        raise AdapterError('INVALID_BUDGET')
    loop = asyncio.get_running_loop()

    # 在事件循环中新开事务，确保回调能观察已提交的取消与撤权。
    async def refresh():
        async with sessions() as db:
            await active_inputs(db, task)
            return CurrentContext(task['execution_epoch'], task['input_refs']['version'], True)

    # 适配器在工作线程内同步等待产品侧复核。
    def current(principal, student, operation):
        return asyncio.run_coroutine_threadsafe(refresh(), loop).result()

    async with sessions() as db:
        task = await b.one(db, _OFFLINE_CLAIM if offline else CLAIM, id=task_id, budget=budget)
        claimed = task is not None
        if claimed:
            if task['input_refs'].get('demo_grade_authorized') and not allow_demo_grades:
                raise AdapterError('DEMO_GRADE_EXECUTION_NOT_AUTHORIZED')
            if not input_store.is_dir() or (not offline and not env_file.is_file()):
                raise AdapterError('MODEL_OR_INPUT_STORE_UNCONFIGURED')
            if offline:
                if not b.demo_profile_autorun(task['course_id']):
                    raise AdapterError('FIXTURE_SCOPE_MISMATCH')
                from src.education.recommendation_fixture import offline_adapter
                adapter = offline_adapter(storage, current, targets=offline_targets)
            else:
                adapter = adapter_factory(storage, current, env_file=env_file)
            await db.commit()
        else:
            task = await b.one(db, """SELECT * FROM ea.task_run WHERE id=:id AND operation='recommend'
                AND status='running' AND lease_until<=now() AND input_refs ? 'budget_limit'""", id=task_id)
            if not task:
                raise AdapterError('TASK_NOT_CLAIMABLE')
    try:
        if claimed:
            async with sessions() as db:
                _, codes = await active_inputs(db, task)
            await asyncio.to_thread(execute_b, task, codes, input_store, adapter, max_calls, offline=offline)
        return await deliver_result(sessions, task, storage)
    except Exception as exc:
        code = exc.code if isinstance(exc, AdapterError) else 'WORKER_FAILED'
        if isinstance(exc, HTTPException) and isinstance(exc.detail, dict):
            code = exc.detail.get('code', code)
        if code in {'HANDOFF_PENDING','ADAPTER_STORE_UNAVAILABLE'}:
            # 首次执行已完成时提前结束租约；接手旧任务且读不到日志时保留原始事实。
            if claimed:
                await mark_pending(sessions, task)
            raise AdapterError(code) from exc
        if not claimed and code == 'ADAPTER_RESULT_UNAVAILABLE':
            code = 'JOB_OUTCOME_UNKNOWN'
        async with sessions() as db:
            await fail_running(db, task, code)
        raise AdapterError(code) from exc
