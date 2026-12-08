"""Check the teacher and student resource detail contracts without a server."""

import json
from pathlib import Path
import sys
from unittest import TestCase
from uuid import UUID

DEMO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(DEMO / "scripts"))
from test_generation_fixture_http import resource_view_validator


def identifier(number):
    return str(UUID(int=number))


def resource_view():
    return {
        "resource_id": identifier(1),
        "course_id": 19,
        "title": "Conditional expressions",
        "kind": "exercise",
        "version": {
            "id": identifier(2),
            "resource_id": identifier(1),
            "course_id": 19,
            "title": "Conditional expressions",
            "kind": "exercise",
            "version": 2,
            "processing_state": "ready",
            "generation_mode": "teacher",
            "provenance": "demo",
            "forced_review": True,
            "content_hash": "b" * 64,
            "policy_version_id": identifier(3),
            "validation_verdict": "pass",
            "review_verdict": "approve",
            "publication_action": "publish",
            "etag": '"2"',
        },
        "content": {
            "title": "Conditional expressions",
            "body_text": "",
            "questions": [],
            "knowledge_point_ids": [identifier(4)],
            "source_refs": [
                {"resource_version_id": identifier(5), "locator": "5.5", "content_hash": "a" * 64},
            ],
        },
        "etag": '"2"',
    }


def source_material():
    return {
        "resource_id": identifier(6),
        "resource_version_id": identifier(5),
        "version": 1,
        "title": "Chapter 5",
        "locator": "5.5",
        "content_hash": "a" * 64,
        "body_text": "",
    }


class ResourceViewContractTests(TestCase):
    def test_resource_contract_definitions_match_runtime_snapshot(self):
        contract = json.loads((DEMO / "deliverables/02-design/openapi.json").read_text(encoding="utf-8"))
        snapshot = json.loads(
            (DEMO / "upstream/learnhouse/apps/api/src/education/business_schema.json").read_text(encoding="utf-8")
        )
        for name in ("ResourceView", "ResourceVersionSummary", "SourceMaterialView"):
            with self.subTest(schema=name):
                self.assertEqual(contract["components"]["schemas"][name], snapshot["components"]["schemas"][name])

    def test_teacher_detail_accepts_versioned_source(self):
        response = resource_view()
        source = source_material()
        response["source_materials"] = [source]
        validator = resource_view_validator()
        for body in ("Exact source version text", ""):
            with self.subTest(body=body):
                source["body_text"] = body
                validator.validate(response)

    def test_student_detail_does_not_require_source_materials(self):
        resource_view_validator().validate(resource_view())

    def test_incomplete_or_non_versioned_source_material_is_invalid(self):
        validator = resource_view_validator()
        response = resource_view()
        missing_body = source_material()
        del missing_body["body_text"]
        for source in (
            missing_body,
            {**source_material(), "version": 0},
            {**source_material(), "resource_version_id": "latest"},
        ):
            with self.subTest(source=source):
                response["source_materials"] = [source]
                self.assertFalse(validator.is_valid(response))
