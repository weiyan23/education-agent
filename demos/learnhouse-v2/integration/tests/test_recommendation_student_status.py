"""学生端正式 B 任务状态投影单元测试。"""
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from jsonschema import Draft202012Validator


DEMO = Path(__file__).resolve().parents[2]
API = DEMO / 'upstream/learnhouse/apps/api'


class Rejected(Exception):
    # 保存稳定错误码，模拟业务权限边界。
    def __init__(self, code, status):
        self.code = code
        self.status = status
        super().__init__(code)


class StudentResearchStatusTests(unittest.IsolatedAsyncioTestCase):
    # 用最小依赖加载状态模块，并准备当前画像与任务事实。
    async def asyncSetUp(self):
        business = ModuleType('src.education.business')
        business.one = AsyncMock()
        business.etag = lambda value: f'"{value}"'
        business.clean = lambda value: value
        recommendation_import = ModuleType('src.education.recommendation_import')
        security = ModuleType('src.education.security')
        security.require_course = AsyncMock()
        security.fail = lambda code, status, *args: (_ for _ in ()).throw(Rejected(code, status))
        src = ModuleType('src')
        education = ModuleType('src.education')
        education.business = business
        education.recommendation_import = recommendation_import
        stubs = {
            'src': src,
            'src.education': education,
            'src.education.business': business,
            'src.education.recommendation_import': recommendation_import,
            'src.education.security': security,
        }
        self.enterContext(patch.dict(sys.modules, stubs))
        spec = importlib.util.spec_from_file_location(
            'tested_recommendation_student_status',
            API / 'src/education/recommendation_lifecycle.py',
        )
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.business = business
        self.require_course = security.require_course
        self.profile_id = str(uuid4())
        self.profile = {'id': self.profile_id, 'version': 4}
        self.task_id = str(uuid4())
        self.task = {
            'id': self.task_id,
            'status': 'queued',
            'execution_epoch': 0,
            'error_code': None,
            'result_refs': {},
            'updated_at': '2026-12-10T08:00:00+08:00',
        }
        self.actor = type('Actor', (), {
            'role': 'student', 'user_id': 20, 'org_id': 1, 'principal_id': str(uuid4()),
        })()
        schemas = json.loads((API / 'src/education/business_schema.json').read_text())
        self.validator = Draft202012Validator({
            **schemas, '$ref': '#/components/schemas/ResearchRecommendationStatus',
        })

    # 学生不能查询其他学生的研究任务，也不能借此探测课程任务编号。
    async def test_only_student_owner_can_read_status(self):
        with self.assertRaises(Rejected) as rejected:
            await self.module.student_status(None, self.actor, 10, 21)

        self.assertEqual((rejected.exception.code, rejected.exception.status), ('SCOPE_DENIED', 403))
        self.business.one.assert_not_awaited()

    # 没有画像时返回可渲染的未开始状态，不伪造任务或版本。
    async def test_missing_profile_is_not_started(self):
        self.business.one.return_value = None

        result = await self.module.student_status(None, self.actor, 10, 20)

        self.validator.validate(result)
        self.assertEqual((result['state'], result['profile_version']), ('not_started', 0))
        self.assertIsNone(result['task_id'])
        self.assertFalse(result['can_cancel'])

    # 当前画像尚未登记推荐时只显示等待登记，不回退到旧画像任务。
    async def test_current_profile_without_task_ignores_old_jobs(self):
        self.business.one.side_effect = [self.profile, None]

        result = await self.module.student_status(None, self.actor, 10, 20)

        self.validator.validate(result)
        self.assertEqual(result['profile_version_id'], self.profile_id)
        self.assertEqual(result['state'], 'not_started')
        self.assertIsNone(result['task_id'])

    # 排队任务返回取消所需的任务号、执行代次和ETag，但不返回冻结输入。
    async def test_queued_task_is_cancellable(self):
        self.business.one.side_effect = [self.profile, self.task]

        result = await self.module.student_status(None, self.actor, 10, 20)

        self.validator.validate(result)
        self.assertEqual((result['state'], result['task_id']), ('queued', self.task_id))
        self.assertTrue(result['can_cancel'])
        self.assertFalse(result['can_recover'])
        self.assertNotIn('input_refs', result)

    # 已封存但未交回的结果明确显示可恢复，并沿用同一任务而不是重新调用模型。
    async def test_handoff_pending_exposes_recovery_only(self):
        self.task.update(status='running', error_code='HANDOFF_PENDING')
        self.business.one.side_effect = [self.profile, self.task]
        with patch.object(self.module, 'recovery_state', return_value='handoff_ready'):
            result = await self.module.student_status(None, self.actor, 10, 20)

        self.validator.validate(result)
        self.assertEqual(result['state'], 'handoff_pending')
        self.assertTrue(result['can_recover'])
        self.assertTrue(result['can_cancel'])
        self.assertIn('同一份结果', result['reason'])

    # 失败只返回稳定错误码对应的学生说明，不返回内部异常文本。
    async def test_failed_task_uses_safe_reason(self):
        self.task.update(status='failed', error_code='STALE_EVIDENCE')
        self.business.one.side_effect = [self.profile, self.task]

        result = await self.module.student_status(None, self.actor, 10, 20)

        self.validator.validate(result)
        self.assertEqual(result['state'], 'failed')
        self.assertIn('学习证据已经变化', result['reason'])
        self.assertFalse(result['can_cancel'])

    # 成功任务把推荐版本回给学生页面，用于核对状态与正式结果属于同一次交付。
    async def test_succeeded_task_returns_recommendation_version(self):
        recommendation_id = str(uuid4())
        self.task.update(status='succeeded', result_refs={
            'recommendation_version_id': recommendation_id,
        })
        self.business.one.side_effect = [self.profile, self.task]

        result = await self.module.student_status(None, self.actor, 10, 20)

        self.validator.validate(result)
        self.assertEqual(result['state'], 'succeeded')
        self.assertEqual(result['recommendation_version_id'], recommendation_id)
        self.assertFalse(result['can_recover'])


if __name__ == '__main__':
    unittest.main()
