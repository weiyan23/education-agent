"""正式路由、正式 B CLI 与临时 PostgreSQL 联调；合成身份，固定模型回答。"""
import csv
import importlib.util
import json
import os
import re
import subprocess
import sys
import unittest
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from test_recommendation_worker import Sample
from research_adapter import AdapterError

DEMO = Path(__file__).resolve().parents[2]
API = DEMO/'upstream/learnhouse/apps/api'
DEPS = all(importlib.util.find_spec(p) for p in ['fastapi','sqlmodel','jsonschema','pgserver','psycopg','httpx'])


class SingleUserDatabase:
    # 仅在临时目录初始化 PostgreSQL，使用项目原始建表 SQL 和种子数据。
    def __init__(self, root):
        import pgserver
        self.bins = Path(pgserver.__file__).parent/'pginstall/bin'
        self.cluster = root/'pg'
        self.output = root/'read.csv'
        subprocess.run([str(self.bins/'initdb'),'-A','trust','-D',str(self.cluster)],check=True,capture_output=True,timeout=60)
        design = DEMO/'deliverables/02-design'
        stub = (design/'validation-upstream-stub.sql').read_text()
        self.run('\n'.join(line for line in stub.splitlines() if not line.startswith('\\'))
                 +'\n'+(design/'schema.sql').read_text()
                 +'\n'+(Path(__file__).with_name('recommendation_import')/'seed.sql').read_text())

    # 单用户实例从标准输入执行语句；兼顾退出码和服务器 SQL 错误。
    def run(self, sql):
        sql = '\n'.join(line for line in sql.splitlines() if line.strip())
        proc = subprocess.run([str(self.bins/'postgres'),'--single','-j','-D',str(self.cluster),'postgres'],
                              input=sql.rstrip(';\n')+';\n\n',capture_output=True,text=True,timeout=60)
        if proc.returncode or 'ERROR:' in proc.stderr:
            raise RuntimeError(proc.stderr)

    # 使用 psycopg 编码参数，仅对测试中的命名绑定进行代换。
    def bind(self, sql, params):
        from psycopg.sql import Literal
        return re.sub(r'(?<!:):(\w+)',lambda m:Literal(params[m[1]]).as_string(),sql)

    # 返回 PostgreSQL 计算出的行；支持验证真实的 UPDATE RETURNING 领取条件。
    def query(self, sql, **params):
        statement = self.bind(sql,params)
        if sql.lstrip().startswith('UPDATE'):
            statement = 'WITH changed AS ('+statement+') SELECT * FROM changed'
            sql = f"CREATE TEMP TABLE captured AS {statement}; COPY (SELECT coalesce(json_agg(c),'[]') FROM captured c) TO '{self.output}' WITH CSV"
        else:
            sql = f"COPY (SELECT coalesce(json_agg(q),'[]') FROM ({statement}) q) TO '{self.output}' WITH CSV"
        self.run(sql)
        with self.output.open() as stream:
            return json.loads(next(csv.reader(stream))[0])

    # 汇集生产函数发出的写语句，由同一 PostgreSQL 事务提交。
    @asynccontextmanager
    async def session(self):
        pending = []
        # 末尾写入失败会回滚事务内的版本、条目、事件和回执。
        async def commit():
            if pending:
                self.run('BEGIN;\n'+';\n'.join(pending)+';\nCOMMIT;')
                pending.clear()
        yield SimpleNamespace(pending=pending,commit=commit)

    # 将行转换成生产驱动使用的租约时间和 Decimal 类型。
    async def rows(self, db, sql, **params):
        result = self.query(sql,**params)
        for row in result:
            if row.get('lease_until'):
                row['lease_until'] = datetime.fromisoformat(row['lease_until'])
            if 'budget_limit' in row:
                row['budget_limit'] = Decimal(str(row['budget_limit']))
        return result

    # 返回第一条记录或空值。
    async def one(self, db, sql, **params):
        result = await self.rows(db,sql,**params)
        return result[0] if result else None

    # 行锁的并发竞争不在单用户测试中模拟，业务写入仍使用原 SQL。
    async def execute(self, db, sql, **params):
        if not sql.lstrip().startswith('SELECT'):
            db.pending.append(self.bind(sql,params))


# 仅替换 LMS 启动依赖，业务路由、数据验证和命令幂等实现保持正常。
def upstream_stubs():
    # 所有请求必须显式注入会话及测试身份。
    async def placeholder():
        raise AssertionError('missing dependency override')
    modules = {}
    for name, symbols in {
        'src.core.events.database':['get_db_session'],'src.security.auth':['get_current_user'],
        'src.db.users':['PublicUser'],'src.db.courses.courses':['Course'],'src.db.courses.chapters':['Chapter','LockType'],
        'src.db.courses.activities':['Activity','ActivityTypeEnum','ActivitySubTypeEnum','ActivityLockType'],
        'src.db.courses.assignments':['Assignment','GradingTypeEnum']}.items():
        mod = ModuleType(name)
        for symbol in symbols:
            setattr(mod,symbol,placeholder if symbol.startswith('get_') else type(symbol,(),{}))
        modules[name] = mod
    return modules


class DemoTestBase(unittest.IsolatedAsyncioTestCase):
    # 真实 HTTP 路由连接临时 PostgreSQL；权限和课程策略上游在测试中注入。
    async def asyncSetUp(self):
        import httpx
        from fastapi import FastAPI
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.pg = SingleUserDatabase(self.root)
        self.sample = Sample(self.root,student=2)
        self.enterContext(patch.object(sys,'path',[str(API),*sys.path]))
        self.enterContext(patch.dict(sys.modules,upstream_stubs()))
        from src.education import business_routes as rt, recommendation_worker as worker, recommendation_lifecycle as lc
        from src.education.security import Actor
        self.rt, self.worker = rt, worker
        pg = self.pg
        aid = pg.query('SELECT id FROM ea.principal WHERE user_id=2')[0]['id']
        self.actor = Actor(aid,2,1,'student','','qa','',())
        self.logged_in = self.actor
        self.membership = self.enterContext(patch.object(lc,'require_course',AsyncMock()))
        self.enterContext(patch.object(rt.ri,'require_course',AsyncMock()))
        self.enterContext(patch.object(worker,'require_current_actor',AsyncMock(return_value=self.actor)))
        self.enterContext(patch.object(rt.b,'current_policy',AsyncMock(return_value={'maximum_task_budget':2})))
        for name in ('execute','one','rows'):
            self.enterContext(patch.object(rt.b,name,getattr(pg,name)))
        pin = pg.query("""SELECT ab.id AS binding_id,ab.version AS binding_version,rec.id AS recipient_id,
            ab.resource_version_id,ab.publication_event_id,json_build_object('java.condition',kp.id) AS knowledge_point_ids
            FROM ea.assignment_binding ab JOIN ea.assignment_recipient rec ON rec.binding_id=ab.id CROSS JOIN ea.knowledge_point kp""")[0]
        self.enterContext(patch.object(rt.ri,'live_matches',AsyncMock(side_effect=lambda *a,**kw:[pin.copy()] if a[3] else [])))
        self.enterContext(patch.dict(os.environ,EA_RECOMMENDATION_STORE=str(self.sample.store),
                                   EA_RECOMMENDATION_INPUT_STORE=str(self.root),EA_RECOMMENDATION_TASK_BUDGET='1'))
        app = FastAPI()
        app.include_router(rt.router)
        # 每次 HTTP 请求持有自己的写入事务。
        async def session():
            async with pg.session() as db:
                yield db
        app.dependency_overrides[rt.get_db_session] = session
        app.dependency_overrides[rt.require_actor] = lambda:self.logged_in
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test'))
        evidence = pg.query('SELECT id FROM ea.evidence_event')[0]['id']
        row = self.sample.row
        pg.run(pg.bind("""INSERT INTO ea.task_run(id,org_id,course_id,requested_by,operation,idempotency_key,input_hash)
            VALUES(:base,1,10,:actor,'profile_update','profile',repeat('a',64));
            INSERT INTO ea.profile_version(id,org_id,course_id,student_id,version,trigger_type,trigger_event_key,
            task_id,method_kind,capability_status,method_version,provenance,evidence_manifest,research_fields,input_hash)
            VALUES(:pid,1,10,2,1,'rebuild','p',:base,'research_prototype','unvalidated','qa','demo',
            CAST(:manifest AS jsonb),CAST(:fields AS jsonb),repeat('b',64))""",
            dict(base=uuid4(),actor=aid,pid=row['id'],manifest=json.dumps([{'record_id':'synthetic-e1','evidence_id':evidence}]),
                 fields=json.dumps(row['research_fields']))))
        self.base = '/courses/10/students/2/recommendations'
        options = dict(params={'profile_version_id':str(row['id'])},headers={'Idempotency-Key':'register'})
        r = await self.client.post(self.base+'/jobs',**options)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual((await self.client.post(self.base+'/jobs',**options)).json(),r.json())
        self.job = UUID(r.json()['task_id'])
        self.url = '/tasks/'+str(self.job)

    # 按生产入口运行一次 worker，替换网络回复；禁止重复调用供应商。
    async def work(self, cap='1',recommend=True):
        return await self.worker.run_one(self.pg.session,self.job,Decimal(cap),1,self.root,self.sample.store,self.sample.env,
                lambda store,current,**kw:self.sample.adapter(current=current,recommend=recommend))

    # 模拟进程在运行中退出，可选择先写出真实 B CLI 的封存产物。
    async def expire(self,sealed):
        from recommendation_execution import execute_b
        async with self.pg.session() as db:
            task = await self.pg.one(db,self.worker.CLAIM,id=self.job,budget=1)
        if sealed:
            execute_b(task,self.sample.codes,self.root,self.sample.adapter(),1)
        self.pg.run(self.pg.bind("UPDATE ea.task_run SET lease_until=now()-interval '1 second' WHERE id=:job",dict(job=self.job)))

    # 对照接口 schema 验证业务端状态投影。
    async def status(self):
        from jsonschema import Draft202012Validator
        res = await self.client.get(self.url)
        self.assertEqual(res.status_code,200,res.text)
        Draft202012Validator({**self.rt.b.SCHEMAS,'$ref':'#/components/schemas/TaskView'}).validate(res.json())
        return res.json()

    # 按当前执行代次提交状态命令。
    async def command(self,name,view,key='one',epoch=None):
        return await self.client.post(self.url+'/commands',headers={'If-Match':view['etag'],'Idempotency-Key':key},
            json={'command':name,'expected_execution_epoch':view['execution_epoch'] if epoch is None else epoch,'reason':'验收'})


@unittest.skipUnless(DEPS,'需要临时 PostgreSQL 与 HTTP 依赖')
class HandoffTests(DemoTestBase):
    async def test_continue_learning_returns_only_an_eligible_personal_draft(self):
        from dataclasses import replace
        from unittest.mock import AsyncMock
        course = {'id':10, 'class_ids':[11]}
        async def listing(actor, classes):
            with patch.object(self.rt.b, 'rows', AsyncMock(return_value=[course])), \
                    patch.object(self.rt.b, 'require_course', AsyncMock()), \
                    patch.object(self.rt.b, 'course_summary', AsyncMock(return_value={**course, 'class_ids':classes})):
                return await self.rt.b.courses(None, actor)

        self.assertNotIn('resume_attempt_id', await listing(self.actor, [11]))
        self.pg.run("""INSERT INTO ea.attempt(org_id,course_id,recipient_id,binding_id,student_id,attempt_no,
            resource_version_id,rubric_version_id,start_key)
            SELECT rec.org_id,rec.course_id,rec.id,rec.binding_id,rec.student_id,1,ab.resource_version_id,
            ab.rubric_version_id,'test-resume' FROM ea.assignment_recipient rec JOIN ea.assignment_binding ab ON ab.id=rec.binding_id""")
        draft = self.pg.query('SELECT id FROM ea.attempt')[0]['id']
        self.assertEqual((await listing(self.actor, [11]))['resume_attempt_id'], draft)
        self.assertNotIn('resume_attempt_id', await listing(self.actor, []))
        self.assertNotIn('resume_attempt_id', await listing(replace(self.actor, user_id=3), [11]))
        self.pg.run("UPDATE ea.assignment_binding SET status='paused',state_reason='teacher paused the assignment',state_changed_at=now()")
        self.assertNotIn('resume_attempt_id', await listing(self.actor, [11]))

    # 正式登记、领取、真实 CLI、事务导入和学生推荐读取构成同一条流水线。
    async def test_end_to_end(self):
        from jsonschema import Draft202012Validator
        with self.assertRaisesRegex(AdapterError,'TASK_NOT_CLAIMABLE'):
            await self.work('0.5')
        receipt = await self.work()
        view = (await self.client.get(self.base)).json()
        research_status = (await self.client.get(self.base + '/research-status')).json()
        Draft202012Validator({
            **self.rt.b.SCHEMAS, '$ref': '#/components/schemas/RecommendationView',
        }).validate(view)
        Draft202012Validator({
            **self.rt.b.SCHEMAS, '$ref': '#/components/schemas/ResearchRecommendationStatus',
        }).validate(research_status)
        self.assertEqual(view['id'],receipt['recommendation_version_id'])
        self.assertEqual(view['recommendation_version_id'], receipt['recommendation_version_id'])
        self.assertEqual(view['task_id'], receipt['task_id'])
        self.assertEqual(view['profile_version'], 1)
        self.assertEqual((view['state'],view['provenance']),('ready','simulated'))
        self.assertTrue(view['evidence_refs']['synthetic-e1'])
        self.assertEqual(view['evidence_citations'], [{
            'record_id': 'synthetic-e1',
            'evidence_ids': view['evidence_refs']['synthetic-e1'],
        }])
        self.assertEqual(view['evidence_count'], 1)
        self.assertEqual(view['reasoning']['display_reason'], view['reason'])
        self.assertEqual(view['reasoning']['research_reason'], view['research_reason'])
        self.assertNotEqual(view['reason'], view['research_reason'])
        self.assertEqual(view['version_context']['recommendation_version_id'], view['id'])
        self.assertEqual(view['version_context']['profile_version_id'], view['profile_version_id'])
        self.assertEqual(view['version_context']['profile_version'], 1)
        self.assertEqual(view['version_context']['task_id'], receipt['task_id'])
        self.assertRegex(view['version_context']['context_sha256'], r'^[0-9a-f]{64}$')
        self.assertRegex(view['version_context']['artifact_sha256'], r'^[0-9a-f]{64}$')
        self.assertEqual(research_status['state'], 'succeeded')
        self.assertEqual(research_status['task_id'], receipt['task_id'])
        self.assertEqual(research_status['recommendation_version_id'], view['id'])
        self.assertFalse(research_status['can_cancel'])
        self.assertIn(view['id'],view['items'][0]['open_api_path'])
        with self.assertRaisesRegex(AdapterError,'TASK_NOT_CLAIMABLE'):
            await self.work()
        self.assertEqual(self.sample.calls,1)

    # 若数据库连接池在交回时持续超时，恢复入口应即时可用，成功后清理旧故障码。
    async def test_pending_visible_and_recovered(self):
        from sqlalchemy.exc import TimeoutError as PoolTimeout
        with patch.object(self.rt.ri,'import_result',AsyncMock(side_effect=PoolTimeout())):
            with self.assertRaisesRegex(AdapterError,'HANDOFF_PENDING'):
                await self.work()
        projected = (await self.client.get(self.base + '/research-status')).json()
        self.assertEqual(projected['state'], 'handoff_pending')
        self.assertTrue(projected['can_recover'])
        view = await self.status()
        self.assertEqual((view['error_code'],view['can_recover']),('HANDOFF_PENDING',True))
        recovered = (await self.command('recover',view)).json()
        self.assertEqual((recovered['status'],recovered['error_code']),('succeeded',None))
        self.assertEqual(self.sample.calls,1)

    # 提交成功但回执丢失后从数据库重读，保持一份版本、一份事件和原始回执。
    async def test_lost_receipt(self):
        from sqlalchemy.exc import OperationalError
        original = self.rt.ri.import_result
        calls = []
        # 首次提交后注入断线；再次交回时调用原导入函数重读回执。
        async def lost(*args,**kw):
            receipt = await original(*args,**kw)
            calls.append(receipt)
            if len(calls)==1:
                raise OperationalError(None,None,OSError(),connection_invalidated=True)
            return receipt
        with patch.object(self.rt.ri,'import_result',lost):
            receipt = await self.work(recommend=False)
        self.assertEqual(calls,[receipt,receipt])
        self.assertEqual((await self.client.get(self.base)).json()['state'],'insufficient_evidence')
        self.assertEqual(self.pg.query('SELECT count(*) AS n FROM ea.recommendation_version')[0]['n'],1)
        self.assertEqual(self.pg.query("SELECT count(*) AS n FROM ea.outbox_event WHERE event_type='recommendation.imported.B.v1'")[0]['n'],1)
        self.assertEqual(self.sample.calls,1)

    # 仅预算得到课程授权时才能执行；策略收紧后没有模型调用。
    async def test_policy_changed_after_registration(self):
        self.rt.b.current_policy.return_value = {'maximum_task_budget':0}
        with self.assertRaisesRegex(AdapterError,'POLICY_BUDGET_EXCEEDED'):
            await self.work()
        self.assertEqual((await self.status())['status'],'failed')
        self.assertEqual(self.sample.calls,0)

    # 运行过程中产生新画像时，原产物不能交付。
    async def test_profile_superseded(self):
        await self.expire(True)
        self.pg.run(self.pg.bind("""INSERT INTO ea.task_run(id,org_id,course_id,requested_by,operation,
            idempotency_key,input_hash) VALUES(:base,1,10,:actor,'profile_update','next',repeat('a',64));
            INSERT INTO ea.profile_version(org_id,course_id,student_id,version,previous_version_id,trigger_type,
            trigger_event_key,task_id,method_kind,capability_status,method_version,provenance,evidence_manifest,input_hash)
            SELECT org_id,course_id,student_id,2,id,'rebuild','next',:base,method_kind,capability_status,
            method_version,provenance,evidence_manifest,input_hash FROM ea.profile_version WHERE version=1""",
            dict(base=uuid4(),actor=self.actor.principal_id)))
        with self.assertRaisesRegex(AdapterError,'STALE_PROFILE'):
            await self.work()
        self.assertEqual(self.pg.query('SELECT count(*) AS n FROM ea.recommendation_version')[0]['n'],0)
        self.assertEqual(self.sample.calls,1)

    # 已导入的旧推荐遇到新画像时继续可审计，但列表明确失效且练习入口拒绝打开。
    async def test_imported_recommendation_projects_profile_superseded(self):
        receipt = await self.work()
        current = (await self.client.get(self.base)).json()
        binding = current['items'][0]['binding_id']
        self.pg.run(self.pg.bind("""INSERT INTO ea.task_run(id,org_id,course_id,requested_by,operation,
            idempotency_key,input_hash) VALUES(:base,1,10,:actor,'profile_update','next-view',repeat('a',64));
            INSERT INTO ea.profile_version(org_id,course_id,student_id,version,previous_version_id,trigger_type,
            trigger_event_key,task_id,method_kind,capability_status,method_version,provenance,evidence_manifest,input_hash)
            SELECT org_id,course_id,student_id,2,id,'rebuild','next-view',:base,method_kind,capability_status,
            method_version,provenance,evidence_manifest,input_hash FROM ea.profile_version WHERE version=1""",
            dict(base=uuid4(),actor=self.actor.principal_id)))

        stale = (await self.client.get(self.base)).json()
        self.assertEqual(stale['id'], receipt['recommendation_version_id'])
        self.assertEqual((stale['state'], stale['invalidation']['code']),
                         ('stale', 'profile_superseded'))
        self.assertEqual(stale['items'], [])
        self.assertNotIn('evidence_refs', stale)
        self.assertEqual(stale['evidence_citations'], [])
        self.assertEqual(stale['version_context']['recommendation_version_id'], receipt['recommendation_version_id'])
        self.assertEqual(stale['reasoning']['status'], 'stale')
        opened = await self.client.get(
            f"{self.base}/{receipt['recommendation_version_id']}/exercises/{binding}"
        )
        self.assertEqual(opened.status_code, 409)
        self.assertEqual(opened.json()['detail']['code'], 'STALE_RECOMMENDATION')

    # 只有日志健康且没有可用结果时，worker 才将过期任务记为执行结果未知。
    async def test_expired_unsealed_is_unknown(self):
        await self.expire(False)
        self.sample.adapter()
        with self.assertRaisesRegex(AdapterError,'JOB_OUTCOME_UNKNOWN'):
            await self.work()
        result = await self.status()
        self.assertEqual((result['status'],result['error_code']),('failed','JOB_OUTCOME_UNKNOWN'))
        self.assertEqual(self.sample.calls,0)
