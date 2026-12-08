"""Effective grading through formal B with real transactions and an offline model response."""
import json
import os
from decimal import Decimal
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import test_recommendation_handoff as qa
from research_adapter import AdapterError, ResearchAdapter
from test_recommendation_worker import CLI


@unittest.skipUnless(qa.DEPS, 'requires the isolated PostgreSQL test dependencies')
class EffectiveGradeFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_grade_correction_to_current_recommendation(self):
        from sqlalchemy.engine import URL
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        root = Path(self.enterContext(TemporaryDirectory(prefix='grade-recommendation-')))
        pg = qa.SingleUserDatabase(root)
        pg.run('''ALTER TABLE public."user" ADD COLUMN username text DEFAULT 'QA',
            ADD COLUMN email text DEFAULT 'qa@example.invalid', ADD COLUMN is_superadmin boolean DEFAULT false;
            ALTER TABLE public.userorganization ADD COLUMN role_id integer DEFAULT 3;
            INSERT INTO ea.principal(org_id,kind,service_name) VALUES(1,'service','education-demo-worker');
            INSERT INTO ea.attempt(org_id,course_id,recipient_id,binding_id,student_id,attempt_no,
                resource_version_id,rubric_version_id,start_key)
            SELECT r.org_id,r.course_id,r.id,r.binding_id,r.student_id,1,b.resource_version_id,b.rubric_version_id,'qa-grade'
            FROM ea.assignment_recipient r JOIN ea.assignment_binding b ON b.id=r.binding_id;
            INSERT INTO ea.submission(org_id,course_id,attempt_id,student_id,idempotency_key,request_hash,answer_snapshot,provenance)
            SELECT org_id,course_id,id,student_id,'qa-grade',repeat('3',64),'{"content":"DO_NOT_SEND"}','demo' FROM ea.attempt''')
        ctl = [str(pg.bins/'pg_ctl'), '-D', str(pg.cluster)]
        subprocess.run([*ctl,'-o',f"-k {root} -c listen_addresses=''",'-l',str(root/'pg.log'),'-w','start'],
                       check=True, capture_output=True, timeout=30)
        self.addCleanup(subprocess.run,[*ctl,'-m','fast','-w','stop'],check=True,capture_output=True,timeout=30)
        engine = create_async_engine(URL.create('postgresql+psycopg', database='postgres', query={'host':str(root)}))
        self.addAsyncCleanup(engine.dispose)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.enterContext(patch.object(sys,'path',[str(qa.API),*sys.path]))
        self.enterContext(patch.dict(sys.modules,qa.upstream_stubs()))
        from src.education import business as b, recommendation_import as ri
        from src.education.recommendation_grades import next_grade_job
        from src.education.recommendation_worker import run_one
        from src.education.security import Actor

        self.enterContext(patch.dict(os.environ, EA_RECOMMENDATION_AUTO='1'))
        self.enterContext(patch.object(b, 'current_policy', AsyncMock(return_value={'maximum_task_budget':2})))
        async with sessions() as db:
            teacher = await b.one(db, "SELECT id FROM ea.principal WHERE user_id=1")
            student = await b.one(db, "SELECT id FROM ea.principal WHERE user_id=2")
            service = await b.one(db, "SELECT id FROM ea.principal WHERE kind='service'")
            submission = await b.one(db, '''SELECT s.*,a.resource_version_id,a.rubric_version_id,b.policy_version_id
                FROM ea.submission s JOIN ea.attempt a ON a.id=s.attempt_id JOIN ea.assignment_binding b ON b.id=a.binding_id''')
        teacher_actor = Actor(str(teacher['id']),1,1,'teacher',str(service['id']),'QA','',())
        student_actor = Actor(str(student['id']),2,1,'student',str(service['id']),'QA','',())

        async def grade(score, previous=None, *, item_scores=()):
            async with sessions() as db:
                ev = await b.one(db, '''INSERT INTO ea.evaluation(org_id,course_id,submission_id,student_id,
                    rubric_version_id,policy_version_id,source,outcome,score,maximum_score,details,producer_version,actor_id)
                    VALUES(1,10,:submission,2,:rubric,:policy,'teacher','scored',:score,100,CAST(:details AS jsonb),
                    'qa',:teacher) RETURNING id''',
                    submission=submission['id'],rubric=submission['rubric_version_id'],policy=submission['policy_version_id'],
                    score=score,details=json.dumps({'item_scores': item_scores}),teacher=teacher['id'])
                revision = await b.add_grade(db,teacher_actor,submission,ev['id'],'QA',
                                             previous['revision'] if previous else 0,previous['id'] if previous else None)
                await db.commit()
                return revision

        inputs, results, config = root/'inputs', root/'results', root/'offline.env'
        inputs.mkdir(mode=0o700)
        config.write_text('ZZZ_MODEL=qa\nZZZ_BASE_URL=https://offline.invalid\nZZZ_API_KEY=fixture\n')
        budget = Decimal('1')
        first = await grade(25)
        self.assertIsNone(await next_grade_job(sessions,budget,inputs))
        stale_job = await next_grade_job(sessions,budget,inputs,allow_demo=True)
        self.assertIsNotNone(stale_job)
        async with sessions() as db:
            old_job = await b.one(db, 'SELECT input_refs FROM ea.task_run WHERE id=:id', id=stale_job)
        old_input = json.loads((inputs / (old_job['input_refs']['profile_sha256'] + '.json')).read_text())
        self.assertNotIn('item_scores', old_input['evidence'][0])
        corrected = await grade(90, first, item_scores=[
            {'item_id': 'q1', 'score': 50, 'feedback': 'DO_NOT_SEND'},
            {'item_id': 'q2', 'score': 40},
        ])
        with self.assertRaisesRegex(AdapterError,'STALE_PROFILE'):
            await run_one(sessions,stale_job,budget,1,inputs,results,config,allow_demo_grades=True)
        job = await next_grade_job(sessions,budget,inputs,allow_demo=True)
        self.assertIsNotNone(job)
        self.assertEqual(str(await next_grade_job(sessions,budget,inputs,allow_demo=True)),str(job))
        async with sessions() as db:
            row = await b.one(db,'SELECT input_refs FROM ea.task_run WHERE id=:id',id=job)
        frozen = (inputs/(row['input_refs']['profile_sha256']+'.json')).read_text()
        self.assertNotIn('DO_NOT_SEND',frozen)
        evidence, = json.loads(frozen)['evidence']
        self.assertEqual((evidence['grade_revision_id'],evidence['score']),(str(corrected['id']),90))
        self.assertEqual(evidence['item_scores'], [
            {'item_id': 'q1', 'score': 50, 'maximum_score': 60, 'knowledge_point_count': 1},
        ])
        async with sessions() as db:
            latest = await ri.current_profile(db, student_actor, 10, 2)
        point, = latest['states'].values()
        self.assertEqual((point['state'], point['scored_item_count']), ('unknown', 1))
        with self.assertRaisesRegex(AdapterError,'DEMO_GRADE_EXECUTION_NOT_AUTHORIZED'):
            await run_one(sessions,job,budget,1,inputs,results,config)

        calls = []
        def adapter_factory(storage,current,**kwargs):
            def transport(argv, *, cwd, timeout):
                calls.append(1)
                script = CLI.replace("'synthetic-e1'",repr(evidence['record_id']))
                result = subprocess.run([sys.executable,'-c',script,'recommend',*argv[2:]],cwd=cwd,
                                        timeout=timeout,capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr)
                return result
            return ResearchAdapter(storage,current,fixture_transport=True,transport=transport,**kwargs)

        receipt = await run_one(sessions,job,budget,1,inputs,results,config,adapter_factory,allow_demo_grades=True)
        async with sessions() as db:
            suggestion = await ri.read_decision(db,student_actor,10,2)
        self.assertEqual(suggestion['id'],receipt['recommendation_version_id'])
        self.assertEqual(suggestion['strategy'],'research_B')
        self.assertEqual(suggestion['provenance'],'simulated')
        self.assertIn(evidence['record_id'],suggestion['evidence_refs'])
        self.assertEqual(calls,[1])
        self.assertIsNone(await next_grade_job(sessions,budget,inputs,allow_demo=True))
