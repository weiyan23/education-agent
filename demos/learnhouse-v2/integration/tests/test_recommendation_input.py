"""Synthetic, in-memory profile inputs. No database, model or student execution."""
import json
from tempfile import TemporaryDirectory
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from uuid import UUID

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from profiling.run_store import fingerprint
from profiling_bridge import prepare_research_profile_handoff
from recommendation_input import freeze_registration, exercise_lookup_path, prepare_versioned_context
from research_adapter import AdapterError


class RecommendationInputTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {
            "version": "synthetic-java-v1",
            "concepts": {"java.condition": "Java 条件判断"},
            "prerequisites": [],
            "associations": [],
            "relation_sources": {},
        }
        self.profile = {
            "student_id": "101",
            "status": "completed",
            "failed_steps": [],
            "model_id": "offline-fixture",
            "prompt_version": "offline-fixture-v1",
            "concepts": deepcopy(self.catalog["concepts"]),
            "evidence": [{
                "record_id": "synthetic-e1", "student_id": "101",
                "split": "train", "problem_id": "synthetic-q1",
                "question": "解释条件 x > 0 的分支。",
                "program": "class Example {}",
                "source": {"file": "synthetic-in-memory", "index": 0},
            }],
            "observations": [{
                "concept_id": "java.condition", "student_id": "101",
                "evidence_id": "synthetic-e1", "kind": "model_inference",
                "status": "Unknown", "description": "离线合成观察，仅验证输入契约。",
            }],
            "summaries": {},
        }
        self.row = {
            "id": UUID("00000000-0000-0000-0000-000000000001"),
            "org_id": 1, "course_id": 10, "student_id": 101, "version": 2,
            "method_kind": "research_prototype",
            "capability_status": "unvalidated",
            "method_version": "synthetic-profile-v1", "provenance": "simulated",
        }
        self.options = {
            "org_id": 1, "course_id": 10, "student_id": 101,
            "expected_profile_id": str(self.row["id"]), "expected_version": 2,
            "allowed_concept_ids": ["java.condition"],
        }

    def prepare(self):
        return prepare_versioned_context(
            self.catalog, self.profile, self.row, **self.options
        )

    def assert_code(self, code):
        with self.assertRaises(AdapterError) as found:
            self.prepare()
        self.assertEqual(found.exception.code, code)

    # 验证依赖哈希、冻结副本、证据映射与篡改拒绝。
    def test_freeze_and_reload_registration(self):
        self.profile['course_id'] = str(self.row['course_id'])
        source = {'profile_sha256': fingerprint(self.profile), 'catalog_sha256': fingerprint(self.catalog),
                  'goal_concept_ids':['java.condition'], 'requirements':['条件判断']}
        self.row.update(research_fields={'recommendation_input': source},
                        evidence_manifest=[{'record_id':'synthetic-e1','evidence_id':'business-e1'}])
        with TemporaryDirectory() as store:
            for obj in (self.catalog, self.profile):
                (Path(store)/(fingerprint(obj)+'.json')).write_text(json.dumps(obj))
            frozen = freeze_registration(store, self.row, ['outside','java.condition'])
            self.assertEqual(frozen, freeze_registration(store,self.row,['java.condition']))
            source['requirements'].clear()
            self.assertEqual(frozen['requirements'], ['条件判断'])
            self.assertNotEqual(frozen['context_sha256'], freeze_registration(store,self.row,['java.condition'])['context_sha256'])
            self.row['evidence_manifest'] = []
            with self.assertRaisesRegex(AdapterError,'UNMAPPED_EVIDENCE'):
                freeze_registration(store,self.row,['java.condition'])
            (Path(store)/(source['profile_sha256']+'.json')).write_text('{}')
            with self.assertRaisesRegex(AdapterError,'INPUT_HASH_MISMATCH'):
                freeze_registration(store,self.row,['java.condition'])

    # 验证画像桥接生成的内容寻址文件和数据库哈希可被推荐登记直接消费。
    def test_profile_bridge_handoff_is_directly_freezable(self):
        profile = deepcopy(self.profile)
        profile.update({
            'course_id': str(self.row['course_id']),
            'is_active': True,
            'is_eligible_for_recommendation': True,
            'method_kind': 'research_prototype',
            'capability_status': 'connected',
            'provenance': 'simulated',
            'states': {
                'java.condition': {
                    'state': 'unknown',
                    'evidence_ids': ['synthetic-e1'],
                    'reason': '离线合成观察，仅验证输入契约。',
                }
            },
            'exposed_issues': [],
        })
        knowledge_point_id = '11111111-1111-1111-1111-111111111111'
        evidence_id = '22222222-2222-2222-2222-222222222222'
        with TemporaryDirectory() as store:
            handoff = prepare_research_profile_handoff(
                profile,
                self.catalog,
                input_store=store,
                profile_version_id=str(self.row['id']),
                version=self.row['version'],
                course_id=self.row['course_id'],
                student_id=self.row['student_id'],
                code_to_uuid={'java.condition': knowledge_point_id},
                evidence_id_by_record={'synthetic-e1': evidence_id},
                method_version=self.row['method_version'],
                provenance=self.row['provenance'],
                goal_concept_ids=['java.condition'],
                requirements=['条件判断'],
            )
            row = {
                **self.row,
                'capability_status': 'connected',
                'research_fields': handoff['research_fields'],
                'evidence_manifest': handoff['evidence_manifest'],
            }
            frozen = freeze_registration(store, row, ['java.condition'])

        self.assertEqual(frozen['profile_version_id'], str(self.row['id']))
        self.assertEqual(frozen['profile_sha256'], handoff['profile_sha256'])
        self.assertEqual(frozen['catalog_sha256'], handoff['catalog_sha256'])
        self.assertEqual(handoff['ea_states'][knowledge_point_id]['evidence_ids'], [evidence_id])

    def test_context_binds_version_hash_and_simulated_source(self):
        result = self.prepare()
        ref = result["profile_ref"]
        self.assertEqual(ref["profile_version_id"], str(self.row["id"]))
        self.assertEqual(ref["version"], 2)
        self.assertEqual(ref["provenance"], "simulated")
        self.assertEqual(ref["capability_status"], "unvalidated")
        self.assertEqual(len(ref["profile_sha256"]), 64)
        context = result["context"]
        self.assertEqual(context["student_id"], "101")
        self.assertEqual(context["concept_context"]["java.condition"]["counts"],
                         {"Unknown": 1})
        self.assertNotIn("decision", context)

    def test_b_artifact_selects_targets_only_for_its_frozen_context(self):
        prepared = self.prepare()
        decision = {"decision": "recommend", "selected_candidate_id": None,
                    "concept_ids": ["java.condition"], "reason": "合成测试",
                    "evidence_ids": ["synthetic-e1"], "relation_ids": [], "uncertainties": []}
        report = {"schema": "recommendation-round-v1", "strategy": "B",
                  "execution_status": "completed", "decision_kind": "model_inference",
                  "student_id": "101", "context_sha256": fingerprint(prepared["context"]),
                  "status": "recommended", "decision": decision}
        self.assertEqual(exercise_lookup_path(prepared, report),
                         f"/courses/10/recommendation-exercises?concept_id=java.condition&profile_version_id={self.row['id']}")
        decision.update(decision="insufficient_evidence", concept_ids=[], evidence_ids=[])
        report["status"] = "insufficient_evidence"
        self.assertIsNone(exercise_lookup_path(prepared, report))
        report["context_sha256"] = "wrong"
        with self.assertRaises(AdapterError):
            exercise_lookup_path(prepared, report)

    def test_missing_profile_is_explicit(self):
        self.row = None
        self.assert_code("PROFILE_NOT_AVAILABLE")

    def test_cross_org_course_and_student_are_rejected(self):
        for field in ("org_id", "course_id", "student_id"):
            with self.subTest(field=field):
                self.row[field] += 1
                self.assert_code("PROFILE_SCOPE_MISMATCH")
                self.row[field] -= 1

    def test_changed_version_or_id_is_rejected_on_recheck(self):
        self.prepare()
        self.row["version"] = 3
        self.assert_code("STALE_PROFILE")
        self.row["version"] = 2
        self.row["id"] = UUID("00000000-0000-0000-0000-000000000002")
        self.assert_code("STALE_PROFILE")

    def test_rule_statistics_cannot_be_used_as_research_profile(self):
        self.row["method_kind"] = "rule_statistics"
        self.assert_code("RESEARCH_PROFILE_REQUIRED")

    def test_disconnected_profile_is_rejected(self):
        self.row["capability_status"] = "not_connected"
        self.assert_code("PROFILE_NOT_AVAILABLE")

    def test_partial_or_foreign_research_profile_is_rejected(self):
        self.profile["status"] = "partial"
        self.assert_code("INCOMPLETE_PROFILE")
        self.profile["status"] = "completed"
        self.profile["student_id"] = "102"
        self.assert_code("INVALID_RESEARCH_PROFILE_CONTEXT")

    def test_test_split_and_invalid_evidence_links_are_rejected(self):
        self.profile["evidence"][0]["split"] = "test"
        self.assert_code("INVALID_RESEARCH_PROFILE_CONTEXT")
        self.profile["evidence"][0]["split"] = "train"
        self.profile["observations"][0]["evidence_id"] = "missing"
        self.assert_code("INVALID_RESEARCH_PROFILE_CONTEXT")

    def test_snapshot_isolated_from_later_input_changes(self):
        before = deepcopy(self.profile)
        result = self.prepare()
        self.assertEqual(self.profile, before)
        self.profile["observations"][0]["description"] = "changed"
        self.assertNotEqual(
            result["context"]["concept_context"]["java.condition"]
                  ["observations"][0]["description"],
            "changed",
        )
        self.assertNotEqual(
            result["profile_ref"]["profile_sha256"],
            self.prepare()["profile_ref"]["profile_sha256"],
        )


if __name__ == "__main__":
    unittest.main()
