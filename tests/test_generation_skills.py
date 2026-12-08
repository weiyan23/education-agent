import copy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from generation.skills import (
    DEFAULT_SKILL_PROFILE,
    load_skill_selection,
    profile_options,
    select_skills,
    validate_library,
    validate_skill_selection,
)


class GenerationSkillTests(unittest.TestCase):
    def setUp(self):
        self.library = {
            'general': '通用指导\n原样保留',
            'specialists': [
                {'id': 'array', 'targets': ['java.array'], 'when': '数组', 'text': '数组说明'},
                {'id': 'numeric', 'targets': ['java.int'], 'when': '数值', 'text': '数值说明'},
            ],
        }

    def test_exact_intersection_in_library_order(self):
        self.assertEqual(select_skills(self.library, ['java.int', 'java.array']), {
            'selected_skill_ids': ['array', 'numeric'],
            'text': '通用指导\n原样保留\n\n数组\n数组说明\n\n数值\n数值说明',
        })

    def test_no_exact_match_keeps_general_only(self):
        self.assertEqual(select_skills(self.library, ['java.array_extra', 'java']), {
            'selected_skill_ids': [], 'text': self.library['general'] + '\n\n',
        })

    def test_builtin_selection_has_original_text_and_provenance(self):
        self.assertEqual(DEFAULT_SKILL_PROFILE, 'numeric-checked-v1')
        self.assertEqual({row['value'] for row in profile_options()}, {
            'none', 'wiki-v1', 'assistant-v1', 'modular-v0', 'numeric-checked-v1', 'hasp-text-v1',
        })
        selection = load_skill_selection(['java.string'])
        self.assertEqual(selection['profile'], DEFAULT_SKILL_PROFILE)
        self.assertIn('repeat-01/candidate-library.json', selection['provenance']['source'])
        self.assertTrue(selection['provenance']['limitations'])
        self.assertEqual(selection['selected_skill_ids'], ['text'])
        for profile in ('wiki-v1', 'assistant-v1', 'modular-v0', DEFAULT_SKILL_PROFILE, 'hasp-text-v1'):
            with self.subTest(profile=profile):
                snapshot = load_skill_selection([], profile=profile)
                library = snapshot['library']
                provenance = snapshot['provenance']
                self.assertTrue(provenance['source'].startswith('experiments/'))
                original_path = Path(__file__).resolve().parents[2] / provenance['source']
                # The independent repository can be checked out without the experimental archive.
                if original_path.is_file():
                    original = json.loads(original_path.read_text(encoding='utf-8'))
                    if 'skill' in original:
                        original = {'general': original['skill'], 'specialists': []}
                    self.assertEqual(library, original)
                self.assertEqual(hashlib.sha256(library['general'].encode()).hexdigest(),
                                 provenance['original_general_sha256'])

    def test_none_selection(self):
        selection = load_skill_selection(['java.int'], profile='none')
        self.assertEqual(selection['schema'], 'generation-skill-selection-v1')
        self.assertIsNone(selection['library'])
        self.assertEqual(selection['text'], '')
        self.assertEqual(selection['selected_skill_ids'], [])
        validate_skill_selection(selection, ['java.int'])

    def test_unknown_profile_rejected(self):
        with self.assertRaises(ValueError):
            load_skill_selection([], profile='unknown')

    def test_builtin_snapshot_rejects_relabeling_and_changed_provenance(self):
        selection = load_skill_selection([], profile='wiki-v1')
        for changes in ({'profile': DEFAULT_SKILL_PROFILE, 'provenance': {}}, {'provenance': {}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_skill_selection({**selection, **changes}, [])

    def test_none_snapshot_rejects_nonnull_source(self):
        selection = load_skill_selection([], profile='none')
        with self.assertRaises(ValueError):
            validate_skill_selection({**selection, 'provenance': {'source': 'file.json'}}, [])

    def test_malformed_library_rejected(self):
        for malformed in (None, {'general': ''}, {'general': 'x', 'specialists': 'x'}):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                validate_library(malformed)
        malformed = copy.deepcopy(self.library)
        malformed['specialists'].append(malformed['specialists'][0])
        with self.assertRaises(ValueError):
            validate_library(malformed)
        malformed['specialists'] = [{'id': 'x', 'targets': [1], 'when': 'x', 'text': 'x'}]
        with self.assertRaises(ValueError):
            validate_library(malformed)

    def test_custom_library_and_snapshot_validation(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'candidate-library.json'
            path.write_text(json.dumps(self.library), encoding='utf-8')
            selection = load_skill_selection(['java.int'], library_path=path)
            self.assertEqual(selection['profile'], 'custom')
            self.assertEqual(selection['library'], self.library)
            path.write_text('{bad json', encoding='utf-8')
            with self.assertRaises(ValueError):
                load_skill_selection([], library_path=path)
            path.write_bytes(b' ' * (1024 * 1024 + 1))
            with self.assertRaisesRegex(ValueError, 'large'):
                load_skill_selection([], library_path=path)
        validate_skill_selection(selection, ['java.int'])
        with self.assertRaises(ValueError):
            validate_skill_selection({**selection, 'provenance': {'source': ''}}, ['java.int'])
        with self.assertRaises(ValueError):
            validate_skill_selection(selection, ['java.array'])
        for key, value in (('text', 'changed'), ('library_sha256', '0' * 64), ('selected_skill_ids', [])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_skill_selection({**selection, key: value}, ['java.int'])
