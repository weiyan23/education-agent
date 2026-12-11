import ast
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

from fastapi import HTTPException
from fastapi.responses import JSONResponse
sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from generation import live_preview


ROUTES = (Path(__file__).resolve().parents[2] /
          "upstream/learnhouse/apps/api/src/education/business_routes.py")


def deny(code, status):
    raise HTTPException(status, code)


def handler(business, course_auth):
    parsed = ast.parse(ROUTES.read_text(encoding="utf-8"))
    node = next(n for n in parsed.body
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "read_generation_preview")
    node.decorator_list = []
    node.args.defaults = []
    env = {"UUID": UUID, "Path": Path, "asyncio": asyncio, "JSONResponse": JSONResponse,
           "b": business, "require_course": course_auth, "fail": deny}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROUTES), "exec"), env)
    return env[node.name]


class GenerationPreviewAccessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.id = UUID(int=1)
        self.row = {"operation": "generate", "status": "running", "requested_by": UUID(int=2),
                    "course_id": 3, "input_refs": {"run_mode": "execute"}, "lease_expired": False}
        self.actor = SimpleNamespace(role="teacher", principal_id=UUID(int=2), org_id=4)
        self.business = SimpleNamespace(one=AsyncMock(return_value=self.row), must=lambda x: x)
        self.course_auth = AsyncMock()
        self.get = handler(self.business, self.course_auth)

    async def test_only_authorized_originating_teacher_gets_draft(self):
        preview = {"phase": "draft", "round": 1, "text": "题目草稿", "truncated": False}
        with patch.object(live_preview, "read_preview", Mock(return_value=preview)):
            response = await self.get(self.id, self.actor, None)
        self.assertEqual(json.loads(response.body), {"status": "running", "preview": preview})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.course_auth.assert_awaited_once_with(None, self.actor, 3, action="content.generate")

    async def test_other_roles_teachers_and_revoked_permissions_do_not_read_draft(self):
        with patch.object(live_preview, "read_preview") as read:
            for role, principal in (("student", UUID(int=2)), ("admin", UUID(int=2)), ("teacher", UUID(int=9))):
                with self.subTest(role=role):
                    with self.assertRaises(HTTPException) as denied:
                        await self.get(self.id, SimpleNamespace(role=role, principal_id=principal, org_id=4), None)
                    self.assertEqual(denied.exception.status_code, 403)
            self.course_auth.side_effect = HTTPException(403)
            with self.assertRaises(HTTPException):
                await self.get(self.id, self.actor, None)
            read.assert_not_called()

    async def test_rejected_task_returns_review_findings_but_not_the_draft(self):
        self.row.update(status="failed", error_code="GENERATION_REJECTED")
        details = [{"round": 2, "failures": [{"dimension": "correctness", "reason": "样例不一致", "location": "样例3"}]}]
        with patch.object(live_preview, "read_preview") as draft, patch.object(
            live_preview, "read_rejection_feedback", Mock(return_value=details)
        ):
            reply = await self.get(self.id, self.actor, None)
        self.assertEqual(json.loads(reply.body), {"status": "failed", "preview": None, "review_feedback": details})
        draft.assert_not_called()

    async def test_finished_cancelled_and_expired_jobs_do_not_return_raw_output(self):
        with patch.object(live_preview, "read_preview") as read:
            for status, expired, expected in (("succeeded", False, "succeeded"),
                                               ("cancelled", False, "cancelled"),
                                               ("running", True, "failed")):
                self.row.update(status=status, lease_expired=expired)
                response = await self.get(self.id, self.actor, None)
                self.assertEqual(json.loads(response.body), {"status": expected, "preview": None})
            read.assert_not_called()
