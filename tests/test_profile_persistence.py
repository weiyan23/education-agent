"""真实学习事件接入、画像版本链持久化与 V2 ea 桥接专项测试套件。"""
import asyncio
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from profiling.adapter import (
    export_evidence_for_evaluation_from_store,
    export_profile_for_recommendation_from_store,
    get_class_learning_summary_for_t11_from_store,
    get_learning_state_for_s08_from_store,
)
from profiling.evidence import create_evidence_packet
from profiling.ingestion import (
    IngestionError,
    from_ea_state,
    ingest_submission_receipt,
    ingest_v2_domain_event,
    to_ea_state,
    to_ea_trigger_type,
)
from profiling.pipeline import ProfileEventPipeline
from profiling.run_store import fingerprint
from profiling.version_store import (
    IdempotencyConflictError,
    ProvenanceIsolationError,
    SQLiteProfileVersionStore,
    VersionConflictError,
)


BRIDGE_PATH = Path(__file__).resolve().parents[1] / 'demos' / 'learnhouse-v2' / 'integration' / 'profiling_bridge.py'
_bridge_spec = importlib.util.spec_from_file_location('profiling_bridge', BRIDGE_PATH)
profiling_bridge = importlib.util.module_from_spec(_bridge_spec)
_bridge_spec.loader.exec_module(profiling_bridge)


class FakeResearchClient:
    """可控测试用研究模型客户端（零网络请求）。"""

    def __init__(self, *, should_fail: bool = False):
        self.model = 'fake-profiling-model'
        self.should_fail = should_fail
        self.calls = 0

    def complete(self, stage, prompt):
        self.calls += 1
        if self.should_fail:
            raise RuntimeError('Simulated model timeout')
        if stage == 'extract':
            return {
                'observations': [
                    {
                        'concept_id': 'java.condition',
                        'status': 'Good',
                        'description': '能够准确写出分支条件判断逻辑。',
                    }
                ]
            }
        if stage == 'summarize':
            return {'evaluation': '条件判断语法表达清晰，边界清晰。'}
        return {}


class TestRealEventIngestion(unittest.TestCase):
    def setUp(self):
        self.ts = '2026-12-03T10:00:00+00:00'

    def test_v2_domain_events_and_honest_non_code_handling(self):
        # 1. 客观布尔判断评分事件不得被伪造为可执行 Java 代码
        raw_bool_grade = {
            'event_id': 'evt_bool_01',
            'source_event_key': 'grade:g_bool_01',
            'event_type': 'grade.effective',
            'org_id': '1',
            'course_id': '101',
            'student_id': '2001',
            'timestamp': self.ts,
            'data_provenance': 'real',
            'payload': {
                'submission_id': 'sub_bool_01',
                'grade_revision_id': 'g_bool_01',
                'problem_id': 'q_bool_01',
                'question_type': 'boolean',
                'judgment_source': 'rule',
                'knowledge_point_ids': ['java.condition'],
                'answer_snapshot': {'answers': [{'item_id': 'q1', 'value': True}]},
                'score': 10,
                'max_score': 10,
            },
            'provenance': {'operator_id': 'service_rule', 'version': 1},
        }
        bundle = ingest_v2_domain_event(raw_bool_grade)
        self.assertEqual(bundle.learning_event['event_type'], 'auto_graded')
        self.assertEqual(bundle.trigger_type, 'grade_effective')
        self.assertFalse(bundle.is_executable_code)
        self.assertEqual(bundle.evidence_packet['evidence_kind'], 'boolean_choice')
        self.assertEqual(bundle.evidence_packet['effective_grade']['score'], 10.0)

    def test_reject_simulated_or_fixture_provenance(self):
        for bad_prov in ('simulated', 'test_fixture', 'synthetic_example'):
            raw = {
                'event_type': 'submission.accepted',
                'course_id': '101',
                'student_id': '2001',
                'timestamp': self.ts,
                'data_provenance': bad_prov,
                'payload': {'submission_id': 'sub_x', 'program': 'class X {}'},
                'provenance': {'operator_id': '2001', 'version': 1},
            }
            with self.assertRaises(IngestionError):
                ingest_v2_domain_event(raw)

    def test_submission_receipt_ingestion_and_fixture_blocking(self):
        pkt = create_evidence_packet(
            student_id='stu_01',
            problem_id='prob_01',
            program='class Main { public static void main(String[] args) {} }',
            question='编写条件判断程序',
            submission_id='sub_live_01',
            received_at=self.ts,
        )
        valid_receipt = {
            'schema': 'submission-receipt-v1',
            'status': 'received',
            'received_at': self.ts,
            'learning_evidence_eligible': True,
            'evidence': pkt,
        }
        bundle = ingest_submission_receipt(valid_receipt, course_id='java_101', knowledge_point_ids=('java.condition',))
        self.assertEqual(bundle.provenance, 'real')
        self.assertTrue(bundle.is_executable_code)

        bad_receipt = dict(valid_receipt, learning_evidence_eligible=False)
        with self.assertRaises(IngestionError):
            ingest_submission_receipt(bad_receipt)

    def test_ea_enum_mappings(self):
        self.assertEqual(to_ea_state('Good'), 'good')
        self.assertEqual(to_ea_state('Bad'), 'bad')
        self.assertEqual(to_ea_state('Unknown'), 'unknown')
        self.assertEqual(from_ea_state('good'), 'Good')
        self.assertEqual(to_ea_trigger_type('grade_revised'), 'grade_corrected')
        self.assertEqual(to_ea_trigger_type('access_revoked'), 'consent_revoked')


class TestProfileVersionPersistenceAndPipeline(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / 'profiles.sqlite3'
        self.catalog = {
            'version': 'java-basics-test-v1',
            'concepts': {'java.condition': '条件判断', 'java.loop': '循环结构'},
            'prerequisites': [],
            'associations': [],
        }
        self.ts1 = '2026-12-03T10:00:00+00:00'
        self.ts2 = '2026-12-03T10:05:00+00:00'
        self.ts3 = '2026-12-03T10:10:00+00:00'

    def tearDown(self):
        self.tmpdir.cleanup()

    def _code_submission_event(self, sub_id='sub_01', event_key='evt_sub_01', ts=None):
        return {
            'event_id': f'id_{event_key}',
            'source_event_key': event_key,
            'event_type': 'submission.accepted',
            'org_id': 'org_1',
            'course_id': 'course_java',
            'student_id': 'stu_1',
            'timestamp': ts or self.ts1,
            'data_provenance': 'real',
            'payload': {
                'submission_id': sub_id,
                'problem_id': 'p_cond_1',
                'question': '用 if 判断正负数',
                'program': 'class Sol { void check(int x) { if (x > 0) System.out.println(1); } }',
                'knowledge_point_ids': ['java.condition'],
            },
            'provenance': {'resource_id': 'p_cond_1', 'version': 1, 'operator_id': 'stu_1'},
        }

    def test_persistent_version_chain_idempotency_and_cas_conflict(self):
        client = FakeResearchClient()
        with SQLiteProfileVersionStore(self.db_path) as store:
            pipe = ProfileEventPipeline(store, client=client, catalog=self.catalog)
            r1 = pipe.ingest_and_apply(self._code_submission_event('sub_01', 'key_01', self.ts1))
            self.assertEqual(r1['status'], 'updated')
            self.assertEqual(r1['version_record']['version'], 1)
            self.assertEqual(r1['version_record']['method_kind'], 'research_prototype')
            self.assertEqual(client.calls, 2)

            # 幂等重放：相同事件键不再调用模型，直接返回 v1
            r1_dup = pipe.ingest_and_apply(self._code_submission_event('sub_01', 'key_01', self.ts1))
            self.assertEqual(r1_dup['status'], 'idempotent_replay')
            self.assertEqual(r1_dup['version_record']['version'], 1)
            self.assertEqual(client.calls, 2)

            # 新增第二次提交，生成 v2（链表指向 v1）
            r2 = pipe.ingest_and_apply(self._code_submission_event('sub_02', 'key_02', self.ts2))
            self.assertEqual(r2['status'], 'updated')
            self.assertEqual(r2['version_record']['version'], 2)
            self.assertEqual(r2['version_record']['previous_version_id'], r1['version_record']['version_id'])

            # CAS 并发冲突验证：拿过期基线 expected_version=1 提交必须失败
            with self.assertRaises(VersionConflictError):
                pipe.ingest_and_apply(
                    self._code_submission_event('sub_03', 'key_03', self.ts3),
                    expected_version=1,
                )

            # 幂等键恶意复用不同内容篡改测试
            tampered = self._code_submission_event('sub_01_tampered', 'key_01', self.ts1)
            with self.assertRaises(IdempotencyConflictError):
                store.record_event(ingest_v2_domain_event(tampered))

        # 重新打开物理 SQLite 文件验证持久性
        with SQLiteProfileVersionStore(self.db_path) as store2:
            cur = store2.get_current_profile('org_1', 'course_java', 'stu_1')
            self.assertIsNotNone(cur)
            self.assertEqual(cur['version'], 2)
            history = store2.list_versions('org_1', 'course_java', 'stu_1')
            self.assertEqual([v['version'] for v in history], [1, 2])
            self.assertEqual(history[0]['status'], 'superseded')
            self.assertEqual(history[1]['status'], 'active')

    def test_partial_failure_does_not_publish_or_overwrite_current(self):
        ok_client = FakeResearchClient(should_fail=False)
        bad_client = FakeResearchClient(should_fail=True)
        with SQLiteProfileVersionStore(self.db_path) as store:
            pipe_ok = ProfileEventPipeline(store, client=ok_client, catalog=self.catalog)
            v1 = pipe_ok.ingest_and_apply(self._code_submission_event('sub_01', 'k1', self.ts1))['version_record']

            pipe_bad = ProfileEventPipeline(store, client=bad_client, catalog=self.catalog)
            res = pipe_bad.ingest_and_apply(self._code_submission_event('sub_02', 'k2', self.ts2))
            self.assertEqual(res['status'], 'partial_kept_previous')
            cur = store.get_current_profile('org_1', 'course_java', 'stu_1')
            self.assertEqual(cur['version_id'], v1['version_id'])

    def test_grade_revision_invalidation_blocks_recommendation_until_rebuilt(self):
        client = FakeResearchClient()
        with SQLiteProfileVersionStore(self.db_path) as store:
            pipe = ProfileEventPipeline(store, client=client, catalog=self.catalog)
            # 1. 初次提交与评分生效
            first = pipe.ingest_and_apply(self._code_submission_event('sub_01', 'k_sub_01', self.ts1))
            rec_before = export_profile_for_recommendation_from_store(store, 'stu_1', 'course_java', org_id='org_1')
            self.assertTrue(rec_before['is_eligible_for_recommendation'])
            self.assertEqual(rec_before['version'], 1)
            self.assertEqual(rec_before['profile_version_id'], first['version_record']['version_id'])

            # 2. 教师改分事件到来且先冻结（暂缓重建），确认推荐立刻被阻断
            rec_id = 'submission:' + fingerprint(['stu_1', 'sub_01'])
            correction_evt = {
                'event_id': 'evt_corr_01',
                'source_event_key': 'grade:g_rev_2',
                'event_type': 'grade.corrected',
                'org_id': 'org_1',
                'course_id': 'course_java',
                'student_id': 'stu_1',
                'timestamp': self.ts2,
                'data_provenance': 'real',
                'payload': {
                    'submission_id': 'sub_01',
                    'grade_revision_id': 'g_rev_2',
                    'record_id': rec_id,
                    'supersedes_record_id': rec_id,
                    'problem_id': 'p_cond_1',
                    'question': '用 if 判断正负数',
                    'program': 'class Sol { void check(int x) { if (x > 0) System.out.println(1); } }',
                    'knowledge_point_ids': ['java.condition'],
                    'reason': '教师复核更正成绩并重写有效证据',
                    'revised_grade': {
                        'score': 95,
                        'max_score': 100,
                        'status': 'effective',
                        'graded_by': 'teacher_01',
                        'graded_at': self.ts2,
                    },
                },
                'provenance': {'resource_id': 'p_cond_1', 'version': 1, 'operator_id': 'teacher_01'},
            }
            paused = pipe.ingest_and_apply(correction_evt, defer_rebuild=True)
            self.assertEqual(paused['status'], 'invalidated_awaiting_rebuild')

            rec_blocked = export_profile_for_recommendation_from_store(store, 'stu_1', 'course_java', org_id='org_1')
            self.assertFalse(rec_blocked['is_eligible_for_recommendation'])
            self.assertEqual(rec_blocked['status'], 'invalidated')
            with self.assertRaisesRegex(ValueError, 'complete active profile'):
                export_evidence_for_evaluation_from_store(store, 'stu_1', 'course_java', org_id='org_1')
            state = get_learning_state_for_s08_from_store(store, 'stu_1', 'course_java', org_id='org_1')
            self.assertFalse(state['is_active'])
            self.assertEqual(state['states'], {})

            # 3. 执行显式重建：基于纯净有效证据产出 v2
            rebuilt = pipe.rebuild_from_store(
                org_id='org_1',
                course_id='course_java',
                student_id='stu_1',
                reason='改分后显式重建画像基线',
                operator_id='teacher_01',
                trigger_event_key='rebuild:g_rev_2',
            )
            self.assertEqual(rebuilt['status'], 'reconstructed')
            self.assertEqual(rebuilt['version_record']['version'], 2)

            # 验证 C/D/S08/T11 全部可读最新 v2
            rec_after = export_profile_for_recommendation_from_store(store, 'stu_1', 'course_java', org_id='org_1')
            self.assertTrue(rec_after['is_eligible_for_recommendation'])
            self.assertEqual(rec_after['version'], 2)

            eval_d = export_evidence_for_evaluation_from_store(store, 'stu_1', 'course_java', org_id='org_1')
            self.assertEqual(eval_d['active_evidence_count'], 1)
            self.assertEqual(eval_d['latest_version'], 2)

            s08 = get_learning_state_for_s08_from_store(store, 'stu_1', 'course_java', org_id='org_1')
            self.assertEqual(s08['version'], 2)
            self.assertTrue(s08['is_active'])

            t11 = get_class_learning_summary_for_t11_from_store(store, 'cls_a', ['stu_1', 'stu_2'], 'course_java', org_id='org_1')
            self.assertEqual(t11['total_authorized_students'], 2)

    def test_provenance_isolation_in_store_commit(self):
        with SQLiteProfileVersionStore(self.db_path) as store:
            sim_evt = ingest_v2_domain_event(
                {
                    'event_type': 'submission.accepted',
                    'org_id': 'org_1',
                    'course_id': 'course_java',
                    'student_id': 'stu_1',
                    'timestamp': self.ts1,
                    'data_provenance': 'simulated',
                    'payload': {'submission_id': 'sim_sub_1', 'program': 'class S {}'},
                    'provenance': {'operator_id': 'sim', 'version': 1},
                },
                allow_simulated=True,
            )
            rec = store.record_event(sim_evt)
            with self.assertRaises(ProvenanceIsolationError):
                store.commit_profile_version(
                    org_id='org_1',
                    course_id='course_java',
                    student_id='stu_1',
                    trigger_type='rebuild',
                    trigger_event_key='mix_attempt',
                    method_kind='rule_statistics',
                    capability_status='not_connected',
                    method_version='v1',
                    provenance='real',
                    profile_snapshot={'student_id': 'stu_1'},
                    states={},
                    evidence_ids=[rec['evidence_id']],
                )


class TestV2PostgresBridgeAndCLI(unittest.TestCase):
    def test_v2_ea_bridge_roundtrip_and_offline_sql_persistence(self):
        ts = '2026-12-03T11:00:00+00:00'
        kp_uuid = '11111111-1111-1111-1111-111111111111'
        domain_event = profiling_bridge.build_v2_event_from_grade_revision(
            org_id=1,
            course_id=10,
            student_id=100,
            submission_row={
                'id': 'sub-uuid-1',
                'resource_version_id': 'rv-uuid-1',
                'answer_snapshot': {'answers': [{'item_id': 'q1', 'value': True}]},
                'provenance': 'demo',
            },
            grade_revision_row={
                'id': 'grade-uuid-1',
                'revision': 1,
                'supersedes_id': None,
                'reason': '客观题规则评分自动生效',
                'actor_id': 'svc-principal-1',
                'created_at': ts,
            },
            evaluation_row={
                'score': 10,
                'maximum_score': 10,
                'source': 'rule',
                'actor_id': 'svc-principal-1',
            },
            resource_version_row={
                'id': 'rv-uuid-1',
                'resource_id': 'res-uuid-1',
                'version': 1,
                'content': {
                    'knowledge_point_ids': [kp_uuid],
                    'questions': [{'item_id': 'q1', 'type': 'boolean', 'maximum_score': 10}],
                },
            },
        )
        # 用研究二本地持久化管线直接消费 V2 桥接出的领域事件
        with SQLiteProfileVersionStore(':memory:') as store:
            pipe = ProfileEventPipeline(store)
            out = pipe.ingest_and_apply(domain_event)
            self.assertEqual(out['status'], 'updated')
            ver = out['version_record']
            self.assertEqual(ver['method_kind'], 'rule_statistics')
            ea_states = profiling_bridge.map_states_to_ea_uuids(ver['states'], {kp_uuid: kp_uuid})
            self.assertEqual(ea_states[kp_uuid]['state'], 'unknown')
            blocked = export_profile_for_recommendation_from_store(store, '100', '10', org_id='1')
            self.assertFalse(blocked['is_eligible_for_recommendation'])
            self.assertEqual(blocked['status'], 'research_profile_required')

        # 使用 Mock Async DB 验证 PostgreSQL 适配 SQL 调用顺序与参数
        executed_calls = []

        async def fake_execute(sql, **params):
            executed_calls.append((sql.strip(), params))

        async def fake_one(sql, **params):
            return None

        inserted = asyncio.run(
            profiling_bridge.persist_profile_version_to_ea(
                fake_execute,
                fake_one,
                org_id=1,
                course_id=10,
                student_id=100,
                trigger_type='grade_effective',
                trigger_event_key='grade:grade-uuid-1',
                trigger_grade_id='grade-uuid-1',
                service_principal_id='svc-principal-1',
                method_kind='rule_statistics',
                capability_status='not_connected',
                method_version='effective-grade-statistics-v1',
                provenance='demo',
                evidence_ids=['22222222-2222-2222-2222-222222222222'],
                ea_states=ea_states,
            )
        )
        self.assertEqual(inserted['version'], 1)
        self.assertEqual(len(executed_calls), 3)
        self.assertIn('pg_advisory_xact_lock', executed_calls[0][0])
        self.assertIn('INSERT INTO ea.task_run', executed_calls[1][0])
        self.assertIn('INSERT INTO ea.profile_version', executed_calls[2][0])

    # 验证完整研究画像写入内容寻址文件、数据库 UUID 和画像完成事件。
    def test_research_profile_handoff_writes_content_hashes_and_uuid_mappings(self):
        kp_uuid = '11111111-1111-1111-1111-111111111111'
        evidence_uuid = '22222222-2222-2222-2222-222222222222'
        catalog = {
            'version': 'java-test-v1',
            'concepts': {'java.condition': '条件判断'},
            'prerequisites': [],
            'associations': [],
            'relation_sources': {},
        }
        profile = {
            'student_id': '100',
            'course_id': '10',
            'status': 'completed',
            'failed_steps': [],
            'is_active': True,
            'is_eligible_for_recommendation': True,
            'method_kind': 'research_prototype',
            'capability_status': 'connected',
            'provenance': 'real',
            'model_id': 'fake-profiling-model',
            'prompt_version': 'profile-test-v1',
            'concepts': catalog['concepts'],
            'evidence': [{
                'record_id': 'submission:one',
                'evidence_id': 'local-evidence-one',
                'student_id': '100',
                'problem_id': 'problem-one',
            }],
            'observations': [{
                'concept_id': 'java.condition',
                'evidence_id': 'submission:one',
                'student_id': '100',
                'kind': 'model_inference',
                'status': 'Bad',
                'description': '边界分支遗漏。',
            }],
            'summaries': {
                'java.condition': {
                    'evaluation': '边界分支需要复核。',
                    'kind': 'model_inference',
                    'counts': {'Bad': 1},
                    'evidence_ids': ['submission:one'],
                }
            },
            'states': {
                'java.condition': {
                    'state': 'bad',
                    'evidence_ids': ['local-evidence-one'],
                    'reason': '边界分支需要复核。',
                }
            },
            'exposed_issues': [{
                'record_id': 'submission:one',
                'evidence_id': 'local-evidence-one',
                'concept_code': 'java.condition',
                'status': 'Bad',
                'description': '边界分支遗漏。',
            }],
        }
        executed_calls = []

        async def fake_execute(sql, **params):
            executed_calls.append((sql.strip(), params))

        async def fake_one(sql, **params):
            return None

        with tempfile.TemporaryDirectory() as tmpdir:
            inserted = asyncio.run(
                profiling_bridge.persist_research_profile_to_ea(
                    fake_execute,
                    fake_one,
                    org_id=1,
                    course_id=10,
                    student_id=100,
                    trigger_type='grade_effective',
                    trigger_event_key='grade:research-one',
                    trigger_grade_id='33333333-3333-3333-3333-333333333333',
                    service_principal_id='44444444-4444-4444-4444-444444444444',
                    method_version='profile-test-v1',
                    provenance='real',
                    exported_profile=profile,
                    catalog=catalog,
                    code_to_uuid={'java.condition': kp_uuid},
                    evidence_id_by_record={'submission:one': evidence_uuid},
                    input_store=tmpdir,
                    goal_concept_ids=['java.condition'],
                    requirements=['优先练习边界条件。'],
                )
            )
            fields = json.loads(inserted['research_fields'])
            states = json.loads(inserted['states'])
            manifest = json.loads(inserted['evidence_manifest'])
            stored_profile = json.loads(
                (Path(tmpdir) / f"{inserted['profile_sha256']}.json").read_text(encoding='utf-8')
            )
            stored_catalog = json.loads(
                (Path(tmpdir) / f"{inserted['catalog_sha256']}.json").read_text(encoding='utf-8')
            )

        self.assertEqual(len(executed_calls), 4)
        self.assertIn('INSERT INTO ea.outbox_event', executed_calls[3][0])
        ready_event = json.loads(executed_calls[3][1]['payload'])
        self.assertEqual(ready_event['profile_version_id'], inserted['id'])
        self.assertEqual(ready_event['profile_sha256'], inserted['profile_sha256'])
        self.assertEqual(ready_event['catalog_sha256'], inserted['catalog_sha256'])
        self.assertEqual(ready_event['method_kind'], 'research_prototype')
        self.assertEqual(stored_profile['profile_version_id'], inserted['id'])
        self.assertNotIn('version_id', stored_profile)
        self.assertEqual(stored_profile['evidence'][0]['evidence_id'], evidence_uuid)
        self.assertEqual(stored_profile['exposed_issues'][0]['knowledge_point_id'], kp_uuid)
        self.assertEqual(stored_catalog, catalog)
        self.assertEqual(manifest, [{'record_id': 'submission:one', 'evidence_id': evidence_uuid}])
        self.assertEqual(states[kp_uuid]['evidence_ids'], [evidence_uuid])
        self.assertEqual(fields['recommendation_input']['profile_sha256'], inserted['profile_sha256'])
        self.assertEqual(fields['recommendation_input']['catalog_sha256'], inserted['catalog_sha256'])
        self.assertEqual(fingerprint(stored_profile), inserted['profile_sha256'])
        self.assertEqual(fingerprint(stored_catalog), inserted['catalog_sha256'])

    # 验证同一研究记录覆盖多个知识点时，每个知识点均绑定独立数据库证据 UUID。
    def test_research_profile_handoff_maps_shared_record_per_concept(self):
        condition_uuid = '11111111-1111-1111-1111-111111111111'
        loop_uuid = '22222222-2222-2222-2222-222222222222'
        condition_evidence_uuid = '33333333-3333-3333-3333-333333333333'
        loop_evidence_uuid = '44444444-4444-4444-4444-444444444444'
        catalog = {
            'version': 'java-shared-v1',
            'concepts': {'java.condition': '条件判断', 'java.loop': '循环'},
            'prerequisites': [],
            'associations': [],
            'relation_sources': {},
        }
        profile = {
            'student_id': '100',
            'course_id': '10',
            'status': 'completed',
            'failed_steps': [],
            'is_active': True,
            'is_eligible_for_recommendation': True,
            'method_kind': 'research_prototype',
            'capability_status': 'connected',
            'provenance': 'real',
            'model_id': 'fake-profiling-model',
            'prompt_version': 'profile-shared-v1',
            'concepts': catalog['concepts'],
            'evidence': [{
                'record_id': 'submission:shared',
                'evidence_id': 'local-shared',
                'student_id': '100',
                'problem_id': 'problem-shared',
            }],
            'observations': [],
            'summaries': {},
            'states': {
                'java.condition': {'state': 'bad', 'evidence_ids': ['local-shared']},
                'java.loop': {'state': 'good', 'evidence_ids': ['local-shared']},
            },
            'exposed_issues': [{
                'record_id': 'submission:shared',
                'concept_code': 'java.condition',
                'status': 'Bad',
                'description': '条件分支遗漏。',
            }],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            handoff = profiling_bridge.prepare_research_profile_handoff(
                profile,
                catalog,
                input_store=tmpdir,
                profile_version_id='55555555-5555-5555-5555-555555555555',
                version=1,
                course_id=10,
                student_id=100,
                code_to_uuid={
                    'java.condition': condition_uuid,
                    'java.loop': loop_uuid,
                },
                evidence_id_by_record={
                    'submission:shared': {
                        'java.condition': condition_evidence_uuid,
                        'java.loop': loop_evidence_uuid,
                    }
                },
                method_version='profile-shared-v1',
                provenance='real',
            )

        self.assertEqual(
            handoff['ea_states'][condition_uuid]['evidence_ids'], [condition_evidence_uuid]
        )
        self.assertEqual(handoff['ea_states'][loop_uuid]['evidence_ids'], [loop_evidence_uuid])
        self.assertEqual(
            handoff['profile']['evidence'][0]['evidence_ids'],
            [condition_evidence_uuid, loop_evidence_uuid],
        )
        self.assertEqual(
            handoff['profile']['exposed_issues'][0]['evidence_id'], condition_evidence_uuid
        )
        self.assertEqual(
            handoff['evidence_manifest'],
            [
                {
                    'record_id': 'submission:shared',
                    'evidence_id': condition_evidence_uuid,
                    'concept_code': 'java.condition',
                },
                {
                    'record_id': 'submission:shared',
                    'evidence_id': loop_evidence_uuid,
                    'concept_code': 'java.loop',
                },
            ],
        )

    def test_cli_manage_profile_store_smoke(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db = tmp / 'cli_store.sqlite3'
            evt_file = tmp / 'event.json'
            evt_file.write_text(
                json.dumps(
                    {
                        'event_type': 'grade.effective',
                        'source_event_key': 'cli_evt_1',
                        'org_id': 'default',
                        'course_id': 'java_basics',
                        'student_id': 'cli_stu_1',
                        'timestamp': '2026-12-03T12:00:00+00:00',
                        'data_provenance': 'real',
                        'payload': {
                            'submission_id': 'cli_sub_1',
                            'problem_id': 'p1',
                            'question_type': 'boolean',
                            'judgment_source': 'rule',
                            'knowledge_point_ids': ['java.condition'],
                            'answer_snapshot': {'answers': [{'item_id': 'q1', 'value': True}]},
                            'score': 5,
                            'max_score': 5,
                        },
                        'provenance': {'operator_id': 'svc', 'version': 1},
                    },
                    ensure_ascii=False,
                ),
                encoding='utf-8',
            )
            ingest_command = [
                sys.executable, 'manage_profile_store.py', '--db', str(db),
                '--course', 'java_basics', '--student', 'cli_stu_1', '--event-file', str(evt_file),
            ]
            preview = subprocess.run(
                [*ingest_command, '--preview'], capture_output=True, text=True, check=True,
            )
            self.assertEqual(json.loads(preview.stdout)['status'], 'preview')
            self.assertFalse(db.exists())
            res_ingest = subprocess.run(
                ingest_command,
                capture_output=True,
                text=True,
                check=True,
            )
            data = json.loads(res_ingest.stdout)
            self.assertEqual(data['version_record']['version'], 1)

            res_hist = subprocess.run(
                [
                    sys.executable, 'manage_profile_store.py',
                    '--db', str(db),
                    '--course', 'java_basics',
                    '--student', 'cli_stu_1',
                    '--history',
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            hist = json.loads(res_hist.stdout)
            self.assertEqual(len(hist['versions']), 1)


if __name__ == '__main__':
    unittest.main()
