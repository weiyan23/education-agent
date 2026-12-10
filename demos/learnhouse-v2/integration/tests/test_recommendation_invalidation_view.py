"""旧正式 B 推荐的实时失效投影单元测试。"""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4


API = Path(__file__).resolve().parents[2] / 'upstream/learnhouse/apps/api'


class Rejected(Exception):
    # 保存稳定业务错误码，模拟 API fail 边界。
    def __init__(self, code, status):
        self.code = code
        self.status = status
        super().__init__(code)


class RecommendationInvalidationViewTests(unittest.IsolatedAsyncioTestCase):
    # 以最小依赖替身加载生产读取模块，并准备一条冻结研究推荐。
    async def asyncSetUp(self):
        business = ModuleType('src.education.business')
        business.one = AsyncMock()
        business.etag = lambda value: f'etag-{value}'
        mapping = ModuleType('src.education.recommendation_mapping')
        mapping.resolve_exercises = AsyncMock()
        security = ModuleType('src.education.security')
        security.fail = lambda code, status, *args: (_ for _ in ()).throw(Rejected(code, status))
        security.require_course = AsyncMock()
        src = ModuleType('src')
        education = ModuleType('src.education')
        education.business = business
        stubs = {
            'src': src,
            'src.education': education,
            'src.education.business': business,
            'src.education.recommendation_mapping': mapping,
            'src.education.security': security,
        }
        self.enterContext(patch.dict(sys.modules, stubs))
        spec = importlib.util.spec_from_file_location(
            'tested_recommendation_import_invalidation',
            API / 'src/education/recommendation_import.py',
        )
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.business = business
        self.profile_id = str(uuid4())
        self.old_profile_id = str(uuid4())
        self.evidence_id = str(uuid4())
        self.binding_one = str(uuid4())
        self.binding_two = str(uuid4())
        self.profile = {
            'id': self.profile_id,
            'evidence_manifest': [{'record_id': 'submission:one', 'evidence_id': self.evidence_id}],
        }
        self.payload = {
            'course_id': 10,
            'student_id': 20,
            'profile_version_id': self.profile_id,
            'version': 7,
            'strategy': 'research_B',
            'provenance': 'real',
            'reason': '面向学生的当前推荐理由',
            'research_reason': '研究模型的原始理由',
            'concept_ids': ['java.condition'],
            'evidence_refs': {'submission:one': [self.evidence_id]},
            'uncertainties': ['样本数量有限'],
            'prompt_version': 'recommendation-v1',
            'research_decision_id': 'research-one',
            'context_sha256': 'a' * 64,
            'artifact_sha256': 'b' * 64,
            'decision': 'recommend',
            'resources': [],
        }
        self.task_id = str(uuid4())
        self.row = {
            'id': str(uuid4()),
            'profile_version_id': self.profile_id,
            'task_id': self.task_id,
            'import_method_version': 'research-B-import-v1',
            'recommendation_created_at': '2026-12-09T08:00:00Z',
            'payload': self.payload,
        }
        self.business.one.return_value = self.row
        self.module.current_profile = AsyncMock(return_value=self.profile)
        self.module.evidence_scope = AsyncMock(
            return_value=({'submission:one': {self.evidence_id}}, {self.evidence_id: str(uuid4())})
        )
        self.module.live_matches = AsyncMock(return_value=[])
        self.actor = type('Actor', (), {'org_id': 1})()

    # 新画像产生后仍返回旧版本审计信息，但状态明确为画像替换失效。
    async def test_profile_superseded_is_visible_as_stale(self):
        self.row['profile_version_id'] = self.old_profile_id
        self.payload['profile_version_id'] = self.old_profile_id

        result = await self.module.read_decision(None, self.actor, 10, 20)

        self.assertEqual(result['id'], self.row['id'])
        self.assertEqual(result['state'], 'stale')
        self.assertEqual(result['invalidation']['code'], 'profile_superseded')
        self.assertEqual(result['invalidation']['current_profile_version_id'], self.profile_id)
        self.assertEqual(result['items'], [])

    # 当前已无可用画像时仍保留旧推荐标识，但不返回旧练习入口。
    async def test_missing_current_profile_is_visible_as_stale(self):
        self.module.current_profile.return_value = None

        result = await self.module.read_decision(None, self.actor, 10, 20)

        self.assertEqual(result['state'], 'stale')
        self.assertEqual(result['invalidation']['code'], 'profile_unavailable')
        self.assertEqual(result['items'], [])

    # 改分或撤权导致证据集合变化时，旧推荐明确显示证据失效。
    async def test_changed_evidence_is_visible_as_stale(self):
        self.module.evidence_scope.return_value = ({}, {})

        result = await self.module.read_decision(None, self.actor, 10, 20)

        self.assertEqual(result['state'], 'stale')
        self.assertEqual(result['invalidation']['code'], 'evidence_changed')
        self.assertIn('证据已变化', result['reason'])

    # 原来存在的练习全部不可访问时，不再伪装成首次无内容。
    async def test_withdrawn_resources_are_stale_not_no_content(self):
        self.payload['resources'] = [self._pin(self.binding_one)]

        result = await self.module.read_decision(None, self.actor, 10, 20)

        self.assertEqual(result['state'], 'stale')
        self.assertEqual(result['invalidation']['code'], 'resources_unavailable')
        self.assertEqual(result['invalidation']['unavailable_count'], 1)

    # 推荐生成时原本就没有匹配资源时继续使用 no_content，不误报为后来失效。
    async def test_original_no_content_remains_distinct_from_invalidation(self):
        result = await self.module.read_decision(None, self.actor, 10, 20)

        self.assertEqual(result['state'], 'no_content')
        self.assertNotIn('invalidation', result)
        self.assertEqual(result['recommendation_version_id'], self.row['id'])
        self.assertEqual(result['profile_version'], 7)
        self.assertEqual(result['research_reason'], '研究模型的原始理由')
        self.assertEqual(result['reasoning'], {
            'display_reason': '面向学生的当前推荐理由',
            'research_reason': '研究模型的原始理由',
            'uncertainties': ['样本数量有限'],
        })
        self.assertEqual(result['evidence_citations'], [{
            'record_id': 'submission:one', 'evidence_ids': [self.evidence_id],
        }])
        self.assertEqual(result['evidence_count'], 1)
        self.assertEqual(result['version_context'], {
            'recommendation_version_id': self.row['id'],
            'profile_version_id': self.profile_id,
            'profile_version': 7,
            'task_id': self.task_id,
            'method_version': 'recommendation-v1',
            'import_method_version': 'research-B-import-v1',
            'context_sha256': 'a' * 64,
            'artifact_sha256': 'b' * 64,
        })

    # 旧推荐只返回审计计数与版本链，不再暴露已经失效的证据标识。
    async def test_stale_response_hides_evidence_identifiers(self):
        self.module.evidence_scope.return_value = ({}, {})

        result = await self.module.read_decision(None, self.actor, 10, 20)

        self.assertEqual(result['state'], 'stale')
        self.assertNotIn('evidence_refs', result)
        self.assertEqual(result['evidence_citations'], [])
        self.assertEqual(result['evidence_count'], 1)
        self.assertEqual(result['version_context']['recommendation_version_id'], self.row['id'])
        self.assertEqual(result['reasoning']['status'], 'stale')

    # 部分练习失效时保留仍可访问入口，并给出缺失数量供前端提示。
    async def test_partial_resources_keep_only_current_items(self):
        first, second = self._pin(self.binding_one), self._pin(self.binding_two)
        self.payload['resources'] = [first, second]
        self.module.live_matches.return_value = [{**first, 'title': '仍可练习'}]

        result = await self.module.read_decision(None, self.actor, 10, 20)

        self.assertEqual(result['state'], 'ready')
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['availability'], {
            'status': 'partial', 'unavailable_count': 1, 'total_count': 2,
        })
        self.assertIn(self.row['id'], result['items'][0]['open_api_path'])

    # 构造业务端冻结的资源版本引用。
    def _pin(self, binding_id):
        return {
            'binding_id': binding_id,
            'binding_version': 1,
            'recipient_id': str(uuid4()),
            'resource_version_id': str(uuid4()),
            'publication_event_id': str(uuid4()),
            'knowledge_point_ids': {'java.condition': str(uuid4())},
        }


if __name__ == '__main__':
    unittest.main()
