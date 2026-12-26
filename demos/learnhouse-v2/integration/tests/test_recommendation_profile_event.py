"""研究画像完成事件到正式 B 登记的无数据库单元测试。"""
import importlib.util
import json
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4


API = Path(__file__).resolve().parents[2] / 'upstream/learnhouse/apps/api'


class AdapterError(Exception):
    # 保存稳定错误码，模拟生产适配器异常。
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class HTTPException(Exception):
    # 保存 HTTP 状态码，模拟 FastAPI 异常。
    def __init__(self, status_code):
        self.status_code = status_code


class RecommendationProfileEventTests(unittest.IsolatedAsyncioTestCase):
    # 使用最小依赖替身加载生产事件消费者，不连接数据库或模型。
    async def asyncSetUp(self):
        fastapi = ModuleType('fastapi')
        fastapi.HTTPException = HTTPException
        adapter = ModuleType('research_adapter')
        adapter.AdapterError = AdapterError
        recommendation_input = ModuleType('recommendation_input')
        recommendation_input.freeze_grade_registration = lambda *args, **kwargs: {}
        recommendation_input.freeze_registration = lambda store, profile, codes: {
            'profile_version_id': str(profile['id']),
            'version': profile['version'],
            'provenance': profile['provenance'],
            'allowed_concept_ids': list(codes),
        }
        business = ModuleType('src.education.business')
        business.canonical = lambda value: json.dumps(value, sort_keys=True)
        business.digest = lambda value: 'a' * 64
        recommendation_import = ModuleType('src.education.recommendation_import')
        security = ModuleType('src.education.security')
        security.Actor = lambda principal, student, org, role, *rest: SimpleNamespace(
            principal_id=principal, user_id=student, org_id=org, role=role
        )
        security.require_current_actor = AsyncMock(side_effect=lambda db, actor: actor)
        src = ModuleType('src')
        education = ModuleType('src.education')
        education.business = business
        education.recommendation_import = recommendation_import
        stubs = {
            'fastapi': fastapi,
            'research_adapter': adapter,
            'recommendation_input': recommendation_input,
            'src': src,
            'src.education': education,
            'src.education.business': business,
            'src.education.recommendation_import': recommendation_import,
            'src.education.security': security,
        }
        self.enterContext(patch.dict(sys.modules, stubs))
        spec = importlib.util.spec_from_file_location(
            'tested_recommendation_grades',
            API / 'src/education/recommendation_grades.py',
        )
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.business = business
        self.importer = recommendation_import

    # 完整研究画像的事件、哈希、最新版本和证据均一致时才创建正式 B 任务。
    async def test_register_profile_requires_current_hashed_research_profile(self):
        profile_id = str(uuid4())
        evidence_id = str(uuid4())
        profile = {
            'id': profile_id,
            'version': 2,
            'org_id': 1,
            'course_id': 10,
            'student_id': 20,
            'method_kind': 'research_prototype',
            'capability_status': 'connected',
            'provenance': 'real',
            'research_fields': {'recommendation_input': {
                'profile_sha256': 'b' * 64,
                'catalog_sha256': 'c' * 64,
            }},
        }
        event = {
            'org_id': 1,
            'course_id': 10,
            'aggregate_id': profile_id,
            'payload': {
                'student_id': 20,
                'profile_version_id': profile_id,
                'version': 2,
                'method_kind': 'research_prototype',
                'provenance': 'real',
                'profile_sha256': 'b' * 64,
                'catalog_sha256': 'c' * 64,
            },
        }
        writes = []
        self.business.one = AsyncMock(return_value={'id': str(uuid4())})
        self.business.course_knowledge_points = AsyncMock(return_value=SimpleNamespace(
            canonical_code_to_id={'textbook.logic-or': str(uuid4())}
        ))
        self.business.current_policy = AsyncMock(return_value={'maximum_task_budget': 2})
        self.business.execute = AsyncMock(side_effect=lambda db, sql, **params: writes.append((sql, params)))
        self.importer.current_profile = AsyncMock(return_value=profile)
        self.importer.evidence_scope = AsyncMock(
            return_value=({'submission:one': {evidence_id}}, {evidence_id: str(uuid4())})
        )

        job = await self.module.register_profile(None, event, Decimal('1'), Path('/private'))

        self.assertIsNotNone(job)
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][1]['key'], 'auto-profile:' + profile_id)
        refs = json.loads(writes[0][1]['refs'])
        self.assertEqual(refs['profile_version_id'], profile_id)
        self.business.course_knowledge_points.assert_awaited_once_with(None, 1, 10)
        self.assertEqual(refs['allowed_concept_ids'], ['textbook.logic-or'])

        stale = {**event, 'aggregate_id': str(uuid4())}
        with self.assertRaisesRegex(AdapterError, 'STALE_PROFILE'):
            await self.module.register_profile(None, stale, Decimal('1'), Path('/private'))

    # 消费成功标记已发布，登记失败进入死信，二者都在当前事务提交。
    async def test_next_profile_job_projects_event_state(self):
        event = {'id': str(uuid4()), 'payload': {'provenance': 'real'}}
        commits = []

        # 为每个事件消费场景提供独立事务替身。
        @asynccontextmanager
        async def sessions():
            yield SimpleNamespace(commit=AsyncMock(side_effect=lambda: commits.append(1)))

        # 分别执行成功发布与失败死信分支并收集 SQL。
        async def run_case(result=None, error=None):
            calls = iter([None, event])
            self.business.one = AsyncMock(side_effect=lambda *args, **kwargs: next(calls))
            writes = []
            self.business.execute = AsyncMock(
                side_effect=lambda db, sql, **params: writes.append(sql)
            )
            if error:
                self.module.register_profile = AsyncMock(side_effect=AdapterError(error))
            else:
                self.module.register_profile = AsyncMock(return_value=result)
            found = await self.module.next_profile_job(sessions, 1, Path('/private'))
            return found, writes

        found, writes = await run_case(result='job-one')
        self.assertEqual(found, 'job-one')
        self.assertTrue(any('published_at=now()' in sql for sql in writes))

        found, writes = await run_case(error='STALE_PROFILE')
        self.assertIsNone(found)
        self.assertTrue(any('dead_letter_at=now()' in sql for sql in writes))

        with self.assertRaisesRegex(AdapterError, 'INPUT_ARTIFACT_UNAVAILABLE'):
            await run_case(error='INPUT_ARTIFACT_UNAVAILABLE')
        self.assertEqual(len(commits), 2)


if __name__ == '__main__':
    unittest.main()
