"""使用真实 B CLI 的测试执行器，只替换供方网络响应。"""
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import test_recommendation_input as inputs
from profiling.run_store import fingerprint
from recommendation_input import freeze_registration
from recommendation_execution import execute_b
from research_adapter import AdapterError, CurrentContext, ResearchAdapter
from recommendation_artifact import completed_result, read_result
from recommendation_presentation import build_student_recommendation_reason

# 子进程仍调用真实入口、运行记录与业务校验；仅 send_chat 返回固定内容。
CLI = """
import json, runpy, sys
from unittest.mock import patch
recommend = sys.argv.pop(1)=='recommend'
decision = {'decision':'recommend' if recommend else 'insufficient_evidence',
    'selected_candidate_id':None,'concept_ids':['java.condition'] if recommend else [],
    'reason':'合成验收', 'relation_ids':[], 'evidence_ids':['synthetic-e1'] if recommend else [], 'uncertainties':[]}
with patch('profiling.api_client.send_chat',return_value={'choices':[{'finish_reason':'stop',
    'message':{'content':json.dumps(decision)}}]}):
    sys.argv=sys.argv[1:]
    runpy.run_path(sys.argv[0],run_name='__main__')
"""


class Sample:
    # 准备测试画像私有产物和引用，同时支持 PostgreSQL 样例的学生编号。
    def __init__(self, root, student=101):
        sample = inputs.RecommendationInputTests()
        sample.setUp()
        self.root = root
        self.store = root/'results'
        self.env = root/'fixture.env'
        self.env.write_text('ZZZ_MODEL=qa\nZZZ_BASE_URL=https://offline.invalid\nZZZ_API_KEY=fixture\n')
        sample.profile['course_id'] = '10'
        for item in [sample.profile,*sample.profile['evidence'],*sample.profile['observations']]:
            item['student_id'] = str(student)
        source = {'status':'unvalidated','source':'fixture','method_version':'qa'}
        for key, obj in [('catalog_sha256',sample.catalog),('profile_sha256',sample.profile)]:
            source[key] = fingerprint(obj)
            (root/(source[key]+'.json')).write_text(json.dumps(obj))
        self.row = dict(sample.row,version=1,student_id=student,method_version='qa',
                        research_fields={'recommendation_input':source},
                        evidence_manifest=[{'record_id':'synthetic-e1','evidence_id':'qa-id'}])
        self.codes = set(sample.catalog['concepts'])
        self.task = dict(id=uuid4(),requested_by=uuid4(),org_id=1,course_id=10,execution_epoch=0,
                         input_refs=freeze_registration(root,self.row,self.codes),
                         lease_until=datetime.now(timezone.utc)+timedelta(minutes=10))
        self.calls = 0
        self.active = True

    # 使用适配器的正常执行参数，并可模拟外部响应到达时授权失效。
    def adapter(self, current=None, recommend=True, revoke=False):
        # 检查正式命令和预算，再使用离线网络替身执行相同 CLI。
        def transport(argv, *, cwd, timeout):
            assert Path(argv[2]).name=='run_recommendation.py' and '--execute' in argv
            assert argv[argv.index('--max-calls')+1]=='1'
            self.calls += 1
            result = subprocess.run([sys.executable,'-c',CLI,'recommend' if recommend else 'abstain',*argv[2:]],
                                    cwd=cwd, timeout=timeout, capture_output=True,text=True)
            if result.returncode:
                raise AssertionError(result.stderr)
            if revoke:
                self.active = False
            return result
        return ResearchAdapter(self.store,current or (lambda *_:CurrentContext(0,1,self.active)),
                               fixture_transport=True,transport=transport,env_file=self.env)


class WorkerArtifactTests(unittest.TestCase):
    # 创建独立的私有文件目录。
    def setUp(self):
        self.s = Sample(Path(self.enterContext(TemporaryDirectory())))

    # 两种 B 结果均可导入，且再次执行同一作业不产生额外调用。
    def test_results_and_replay(self):
        for recommend in (False, True):
            self.s.task['id'] = uuid4()
            adapter = self.s.adapter(recommend=recommend)
            result = execute_b(self.s.task,self.s.codes,self.s.root,adapter,1)
            self.assertEqual(result,execute_b(self.s.task,self.s.codes,self.s.root,adapter,1))
            decision = read_result(self.s.store,self.s.task,self.s.row,self.s.task['requested_by'])
            self.assertEqual(decision['decision'],'recommend' if recommend else 'insufficient_evidence')
            if recommend:
                self.assertEqual(decision['research_reason'], '合成验收')
                self.assertEqual(
                    decision['reason'],
                    '本次推荐的题包含Java 条件判断知识点。根据你以往的做题历史，'
                    '你对这些知识点的掌握度为：Java 条件判断：现有证据不足，暂无法判断。故推荐这些练习。',
                )
        self.assertEqual(self.s.calls,2)

    # 推荐文案逐知识点呈现冻结画像状态，且冲突与未知不会被伪装成已掌握。
    def test_student_recommendation_reason_uses_frozen_profile_states(self):
        profile = {
            'states': {
                'java.condition': {'state': 'bad'},
                'java.loop': {'state': 'conflict'},
            }
        }
        catalog = {'concepts': {'java.condition': '条件判断', 'java.loop': '循环'}}
        reason = build_student_recommendation_reason(
            ['java.condition', 'java.loop'], profile, catalog
        )
        self.assertEqual(
            reason,
            '本次推荐的题包含条件判断、循环知识点。根据你以往的做题历史，'
            '你对这些知识点的掌握度为：条件判断：已有证据显示仍需巩固；'
            '循环：不同作答证据不一致，仍需确认。故推荐这些练习。',
        )

    # 外部请求期间撤权时，拒绝封存结果。
    def test_revoked(self):
        with self.assertRaisesRegex(AdapterError,'CONTEXT_REVOKED'):
            execute_b(self.s.task,self.s.codes,self.s.root,self.s.adapter(revoke=True),1)
        self.assertIsNone(completed_result(self.s.store,self.s.task,self.s.task['requested_by']))

    # 输入上下文变化时，模型调用次数保持零。
    def test_changed_context(self):
        self.s.task['input_refs']['requirements']=['changed']
        with self.assertRaisesRegex(AdapterError,'FROZEN_INPUT_MISMATCH'):
            execute_b(self.s.task,self.s.codes,self.s.root,self.s.adapter(),1)
        self.assertEqual(self.s.calls,0)

    # API、worker 和运维命令的启动目录不同，必须定位到同一输入和同一份回执。
    def test_relative_store_names_are_demo_relative(self):
        from recommendation_input import load_frozen_json
        demo = Path(__file__).resolve().parents[2]
        self.s = Sample(Path(self.enterContext(TemporaryDirectory(dir=demo))))
        short_inputs = os.path.relpath(self.s.root,demo)
        short_outputs = os.path.relpath(self.s.store,demo)
        execute_b(self.s.task,self.s.codes,self.s.root,self.s.adapter(),1)
        previous = Path.cwd()
        self.addCleanup(os.chdir,previous)
        os.chdir(self.s.root)
        profile = load_frozen_json(short_inputs,self.s.task['input_refs']['profile_sha256'])
        self.assertEqual(profile['student_id'],'101')
        self.assertIsNotNone(completed_result(short_outputs,self.s.task,self.s.task['requested_by']))
        decision = read_result(short_outputs,self.s.task,self.s.row,self.s.task['requested_by'])
        self.assertEqual(decision['decision'],'recommend')

    # 存储挂载丢失时不得创建新日志或报告模型执行未知。
    def test_missing_journal(self):
        with self.assertRaisesRegex(AdapterError,'ADAPTER_STORE_UNAVAILABLE'):
            completed_result(self.s.store,self.s.task,self.s.task['requested_by'])
        self.assertFalse(self.s.store.exists())


    # 正式产物哈希校验拒绝被改写的报告。
    def test_tampered_report(self):
        execute_b(self.s.task,self.s.codes,self.s.root,self.s.adapter(),1)
        path = self.s.store/str(self.s.task['id'])/'output/recommendation.json'
        path.write_bytes(path.read_bytes()+b' ')
        with self.assertRaisesRegex(AdapterError,'ARTIFACT_HASH_MISMATCH'):
            read_result(self.s.store,self.s.task,self.s.row,self.s.task['requested_by'])

    # 同任务号的产物不能被另一主体取走。
    def test_wrong_actor(self):
        execute_b(self.s.task,self.s.codes,self.s.root,self.s.adapter(),1)
        with self.assertRaisesRegex(AdapterError,'ADAPTER_RESULT_UNAVAILABLE'):
            read_result(self.s.store,self.s.task,self.s.row,uuid4())

    # 封存之后发生目录内容篡改时，正式导入必须拒绝。
    def test_catalog_changed_after_execution(self):
        execute_b(self.s.task,self.s.codes,self.s.root,self.s.adapter(),1)
        path = self.s.store/str(self.s.task['id'])/'inputs/catalog.json'
        data = json.loads(path.read_text())
        data['version'] += '-changed'
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(AdapterError,'FROZEN_INPUT_MISMATCH'):
            read_result(self.s.store,self.s.task,self.s.row,self.s.task['requested_by'])
