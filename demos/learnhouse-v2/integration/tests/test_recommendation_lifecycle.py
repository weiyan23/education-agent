"""正式 HTTP 命令和单用户 PostgreSQL 测试，涵盖取消、恢复、回滚和权限变化。"""
import asyncio
from dataclasses import replace
import os
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4
from fastapi import HTTPException
import test_recommendation_handoff as qa
from research_adapter import AdapterError


@unittest.skipUnless(qa.DEPS,'需要临时 PostgreSQL 与 HTTP 依赖')
class LifecycleTests(qa.DemoTestBase):
    async def test_staff_cannot_recover_a_student_recommendation(self):
        await self.expire(True)
        ready = await self.status()
        self.logged_in = replace(self.actor, role='teacher')
        self.assertEqual((await self.client.get(self.url)).status_code,403)
        self.assertEqual((await self.command('recover',ready)).status_code,403)
        self.logged_in = replace(self.actor, role='admin', grants=(dict(action='operations.manage',course_id=None),))
        self.assertEqual((await self.client.get(self.url)).status_code,200)
        self.assertEqual((await self.command('recover',ready)).status_code,403)
        self.logged_in = self.actor
        self.assertEqual((await self.command('recover',ready)).json()['status'],'succeeded')

    # 验证课程权限、本人限制、乐观并发与幂等取消，并阻止迟到产物提交。
    async def test_cancel_and_scope(self):
        queued = await self.status()
        self.assertTrue(queued['can_cancel'])
        projected = (await self.client.get(self.base + '/research-status')).json()
        self.assertEqual((projected['state'], projected['task_id']), ('queued', str(self.job)))
        self.assertTrue(projected['can_cancel'])
        self.logged_in = self.actor.__class__(str(uuid4()),1,1,'student','','','','')
        self.assertEqual((await self.client.get(self.url)).status_code,403)
        self.assertEqual((await self.command('cancel',queued)).status_code,403)
        self.logged_in = self.actor
        self.assertEqual((await self.command('cancel',queued,epoch=9)).status_code,409)
        await self.expire(True)
        cancel = await self.command('cancel',queued)
        self.assertEqual((cancel.json()['status'],cancel.json()['execution_epoch']),('cancelled',1))
        cancelled = (await self.client.get(self.base + '/research-status')).json()
        self.assertEqual((cancelled['state'], cancelled['execution_epoch']), ('cancelled', 1))
        self.assertFalse(cancelled['can_cancel'])
        self.assertEqual((await self.command('cancel',queued)).json(),cancel.json())
        self.assertEqual((await self.command('recover',cancel.json(),'other')).status_code,409)
        async with self.pg.session() as db:
            with self.assertRaisesRegex(HTTPException,'TASK_CANCELLED'):
                await self.rt.ri.import_result(db,self.actor,10,2,self.job,worker=True)
        self.assertEqual(self.pg.query('SELECT count(*) AS n FROM ea.recommendation_version')[0]['n'],0)
        self.membership.side_effect = HTTPException(403)
        self.assertEqual((await self.command('cancel',queued)).status_code,403)

    # 模拟私有卷暂时卸载，再挂回同一目录；故障期间不能永久消耗任务。
    async def test_store_remount(self):
        await self.expire(True)
        self.sample.store.rename(self.root/'detached')
        view = await self.status()
        self.assertEqual((view['recovery_state'],view['can_recover']),('store_unavailable',False))
        self.assertEqual((await self.command('recover',view)).status_code,503)
        with self.assertRaisesRegex(AdapterError,'ADAPTER_STORE_UNAVAILABLE'):
            await self.work()
        self.assertEqual((await self.status())['status'],'running')
        (self.root/'detached').rename(self.sample.store)
        ready = await self.status()
        self.assertTrue(ready['can_recover'])
        result = await self.command('recover',ready)
        self.assertEqual(result.json()['status'],'succeeded')
        self.assertEqual((await self.command('recover',ready)).json(),result.json())
        self.assertEqual(self.sample.calls,1)

    # 日志存在但产物目录暂时不可读时，不应宣告可以恢复或将任务永久置为失败。
    async def test_report_directory_remounted(self):
        await self.expire(True)
        directory = self.sample.store/str(self.job)/'output'
        directory.rename(self.root/'offline-report')
        self.assertEqual((await self.status())['recovery_state'],'store_unavailable')
        with self.assertRaisesRegex(AdapterError,'ADAPTER_STORE_UNAVAILABLE'):
            await self.work()
        (self.root/'offline-report').rename(directory)
        self.assertEqual((await self.command('recover',await self.status())).json()['status'],'succeeded')
        self.assertEqual(self.sample.calls,1)

    # 区分健康日志中没有结果、尚未到期、服务端配置缺失和禁止付费重发。
    async def test_unknown_vs_active(self):
        await self.expire(False)
        self.sample.adapter()  # 创建可读但无执行记录的日志。
        view = await self.status()
        self.assertEqual(view['recovery_state'],'outcome_unknown')
        self.assertEqual((await self.command('recover',view)).json()['detail']['code'],'JOB_OUTCOME_UNKNOWN')
        self.assertEqual((await self.command('retry',view)).json()['detail']['code'],'RESEARCH_RETRY_UNAVAILABLE')
        with patch.dict(os.environ,EA_RECOMMENDATION_STORE=''):
            self.assertEqual((await self.status())['recovery_state'],'store_unavailable')
        self.pg.run("UPDATE ea.task_run SET lease_until=now()+interval '1 hour' WHERE status='running'")
        self.assertEqual((await self.status())['recovery_state'],'none')
        self.assertEqual(self.sample.calls,0)

    # 在恢复事务最后注入错误，确认版本、条目、交接事件与成功状态全部回滚。
    async def test_recovery_transaction(self):
        await self.expire(True)
        ready = await self.status()
        self.pg.run("""CREATE FUNCTION qa_stop() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'QA_STOP'; END $$;
            CREATE TRIGGER qa_stop BEFORE INSERT ON ea.outbox_event FOR EACH ROW
            WHEN (NEW.event_type='command.receipt') EXECUTE FUNCTION qa_stop()""")
        with self.assertRaisesRegex(RuntimeError,'QA_STOP'):
            await self.command('recover',ready)
        self.assertEqual(self.pg.query("""SELECT (SELECT count(*) FROM ea.recommendation_version) AS v,
            (SELECT count(*) FROM ea.recommendation_item) AS i,(SELECT count(*) FROM ea.outbox_event
            WHERE event_type='recommendation.imported.B.v1') AS e""")[0],dict(v=0,i=0,e=0))
        self.assertEqual((await self.status())['status'],'running')
        self.pg.run('DROP TRIGGER qa_stop ON ea.outbox_event')
        recovered = await self.command('recover',ready)
        self.assertEqual((recovered.json()['status'],recovered.json()['attempt_count']),('succeeded',1))
        self.assertEqual(self.sample.calls,1)

    # 证据权限在执行后变化时，不允许恢复任务或发布结果。
    async def test_stale_evidence(self):
        await self.expire(True)
        self.pg.run("UPDATE ea.note_permission SET revoked_at=now()")
        r = await self.command('recover',await self.status())
        self.assertEqual(r.json()['detail']['code'],'STALE_EVIDENCE')
        self.assertEqual(self.pg.query('SELECT count(*) AS n FROM ea.recommendation_version')[0]['n'],0)

    # 在模型传输尚未返回时让第二个 worker 领取并让学生取消，验证线上请求交错顺序。
    async def test_two_workers_and_inflight_cancel(self):
        started, release = threading.Event(), threading.Event()
        original = self.sample.adapter

        # 在外部调用边界设置屏障，数据库请求仍由正式 worker 发起。
        def blocked(*args,**kwargs):
            adapter = original(*args,**kwargs)
            transport = adapter.transport

            # 第一份请求停在途，直到取消事务提交后才允许返回结果。
            def wait_for_cancel(*args,**kwargs):
                started.set()
                if not release.wait(8):
                    raise RuntimeError('fixture timed out')
                return transport(*args,**kwargs)
            adapter.transport = wait_for_cancel
            return adapter
        with patch.object(self.sample,'adapter',blocked):
            first = asyncio.create_task(self.work())
            try:
                self.assertTrue(await asyncio.to_thread(started.wait,8))
                with self.assertRaisesRegex(AdapterError,'TASK_NOT_CLAIMABLE'):
                    await self.work()
                response = await self.command('cancel',await self.status())
                self.assertEqual(response.json()['status'],'cancelled')
            finally:
                release.set()
                with self.assertRaisesRegex(AdapterError,'TASK_NO_LONGER_ACTIVE'):
                    await first
        view = await self.status()
        self.assertEqual((view['status'],view['attempt_count'],view['execution_epoch']),('cancelled',1,1))
        self.assertEqual(self.pg.query('SELECT count(*) AS n FROM ea.recommendation_version')[0]['n'],0)
        self.assertEqual(self.sample.calls,1)


class ContractTests(unittest.TestCase):
    # 对照可交付 OpenAPI 与运行时校验对象，覆盖演示 fixture 及正式执行模式。
    def test_documented_task_schemas_match_runtime(self):
        import json
        schemas = [json.loads(path.read_text())['components']['schemas'] for path in
                   (qa.DEMO/'deliverables/02-design/openapi.json', qa.API/'src/education/business_schema.json')]
        for name in ('TaskCommand','TaskView','TaskRefs','ResearchRecommendationStatus'):
            with self.subTest(schema=name):
                self.assertEqual(schemas[0][name],schemas[1][name])
