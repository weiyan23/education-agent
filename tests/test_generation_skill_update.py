import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from profiling.api_client import CachedChatClient
from profiling.run_store import RecordedTransport, RunStore, atomic_json, fingerprint
from test_generation import question, request, review
from test_recommendation_comparison import response


LIBRARY = {'general': 'Keep examples reproducible.', 'specialists': [
    {'id': 'array', 'targets': ['a'], 'when': 'Arrays', 'text': 'Check both bounds.'},
    {'id': 'other', 'targets': ['b'], 'when': 'Other', 'text': 'Keep unrelated guidance.'},
]}
ADDITION = {'skill_id': 'array', 'anchor': 'Check both bounds.',
            'addition': '\nCheck each accumulated value.', 'reason': 'A missing boundary case.'}


class SkillUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root/'update'
        self.generation = self.root/'generation'
        self.env = self.root/'absent.env'
        self.q = question()
        self.q2 = dict(self.q, title='另一稿')

    def make_generation(self, *, fail=False, library=LIBRARY):
        from generation.skills import load_skill_selection
        from generation.workflow import run_generation
        req = request()
        library_path = self.root/'library.json'
        atomic_json(library_path, library)
        selection = load_skill_selection(req['target_concept_ids'], profile='custom', library_path=library_path)
        identity = {'request_sha256': fingerprint(req), 'skill_selection_sha256': fingerprint(selection)}
        r = review(self.q)
        if fail:
            r['checks'][0]['status'] = 'fail'
        values = iter([self.q, r, self.q2, review(self.q2)] if fail else [self.q, r])
        with RunStore(self.generation, identity, 4) as store:
            return run_generation(store, self.client(store, lambda *args: response(next(values))),
                                  req, skill_selection=selection)

    def client(self, store, send):
        return CachedChatClient(base_url='https://example.com/v1', api_key='fake', model='test',
            cache_dir=self.root/(store.path.name+'-cache'), max_calls=store.max_calls,
            transport=RecordedTransport(store, send), event_sink=store.api_event)

    def cli(self, *flags, source=True):
        args = ['--generation-run', str(self.generation)] if source else []
        return subprocess.run([sys.executable, '-X', 'utf8', 'update_generation_skills.py', *args,
            '--output', str(self.output), '--cache', str(self.root/'update-cache'),
            '--env-file', str(self.env), *flags], capture_output=True)

    def test_no_feedback_does_not_need_model_configuration(self):
        self.make_generation()
        preview = self.cli()
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(json.loads(preview.stdout)['status'], 'no_update')
        self.assertFalse(self.output.exists())
        for options in [['--execute'], ['--execute', '--resume']]:
            run = self.cli(*options)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(json.loads(run.stdout)['status'], 'no_update')
        report = json.loads((self.output/'skill-update.json').read_text(encoding='utf-8'))
        self.assertEqual(report['reason'], 'no_failure_feedback')
        self.assertEqual(RunStore.inspect(self.output)['requests_reserved'], 0)
        self.assertFalse((self.root/'update-cache').exists())

    def test_preview_identifies_failed_version_and_offers_bound_template(self):
        self.make_generation(fail=True)
        result = self.cli('--version', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        preview = json.loads(result.stdout)
        self.assertEqual(preview['external_feedback_template']['question_sha256'], fingerprint(self.q))
        self.assertEqual(preview['issues'][0]['source'], 'model_review')
        self.assertFalse(self.output.exists())
        final = self.cli()
        self.assertEqual(json.loads(final.stdout)['status'], 'no_update')

    def test_external_feedback_rejects_wrong_version_or_unresolved_pointer(self):
        from generation.skill_update import prepare_update
        self.make_generation(fail=True)
        feedback = self.root/'feedback.json'
        value = {'schema': 'generation-skill-feedback-v1', 'question_sha256': fingerprint(self.q),
            'issues': [{'source': 'human_review', 'location': '/samples/0/output',
                        'problem': 'Output is wrong', 'evidence': 'A calculation'}]}
        raw = '\ufeff' + json.dumps(value, indent=2).replace('\n', '\r\n')
        feedback.write_bytes(raw.encode('utf-8'))
        with self.assertRaises(ValueError):
            prepare_update(self.generation, version=2, feedback_path=feedback)
        prepared = prepare_update(self.generation, version=1, feedback_path=feedback)
        self.assertEqual(prepared['external_feedback'], value)
        self.assertEqual(prepared['external_feedback_raw'], raw)
        value['issues'][0]['location'] = '/samples/-1/output'
        atomic_json(feedback, value)
        with self.assertRaises(ValueError):
            prepare_update(self.generation, version=1, feedback_path=feedback)

    def test_tampered_draft_is_rejected_even_with_changed_report_hash(self):
        from generation.skill_update import prepare_update
        report = self.make_generation(fail=True)
        row = report['versions'][0]
        row['question']['title'] = 'Changed'
        row['question_sha256'] = fingerprint(row['question'])
        row['review']['question_sha256'] = row['question_sha256']
        atomic_json(self.generation/'generation.json', report)
        with self.assertRaises(ValueError):
            prepare_update(self.generation, version=1)

    def test_additions_keep_other_skills_and_allow_a_second_round(self):
        from generation.skill_update import apply_additions
        with self.assertRaises(ValueError):
            apply_additions(LIBRARY, [dict(ADDITION, delete='old text')])
        first = apply_additions(LIBRARY, [ADDITION])
        second = apply_additions(first, [dict(ADDITION, anchor='Check each accumulated value.',
                                             addition='\nRecalculate sample outputs.')])
        self.assertEqual(second['general'], LIBRARY['general'])
        self.assertEqual(second['specialists'][1], LIBRARY['specialists'][1])
        self.assertEqual(second['specialists'][0], dict(LIBRARY['specialists'][0],
            text='Check both bounds.\nCheck each accumulated value.\nRecalculate sample outputs.'))

    def test_candidate_can_resume_with_zero_new_requests(self):
        from generation.skill_update import prepare_update, run_skill_update
        from generation.skills import load_skill_selection
        self.make_generation(fail=True)
        source = prepare_update(self.generation, version=1)
        for resume in [False, True]:
            with RunStore(self.output, {'test': 1}, 1, resume=resume) as store:
                def send(*args):
                    self.assertFalse(resume)
                    return response({'additions': [ADDITION]})
                report = run_skill_update(store, self.client(store, send), source)
                self.assertEqual(report['status'], 'candidate_ready')
                self.assertEqual(len(store.state['attempts']), 1)
        files = {'parent-library.json', 'feedback.json', 'patch.json', 'candidate-library.json',
                 'library.diff', 'skill-update.json'}
        self.assertTrue(files <= {p.name for p in self.output.iterdir()})
        next_selection = load_skill_selection(['a'], profile='custom', library_path=self.output/report['candidate_library'])
        self.assertIn(ADDITION['addition'].strip(), next_selection['text'])
        changed = source | {'teacher_requirements': ['Changed']}
        with RunStore(self.output, {'test': 1}, 1, resume=True) as store:
            with self.assertRaisesRegex(ValueError, 'source does not match'):
                run_skill_update(store, None, changed)
        self.assertEqual(self.cli('--trace', source=False).returncode, 0)

    @patch('time.sleep')
    def test_invalid_patch_respects_retry_budget(self, _sleep):
        from generation.skill_update import prepare_update, run_skill_update
        self.make_generation(fail=True)
        source = prepare_update(self.generation, version=1)
        with RunStore(self.output, {'test': 1}, 2) as store:
            result = run_skill_update(store, self.client(store, lambda *args: response({'delete': 'everything'})), source)
            self.assertEqual(len(store.state['attempts']), 2)
        self.assertEqual(result['status'], 'failed')
        self.assertFalse((self.output/'candidate-library.json').exists())

    def test_candidate_that_would_exceed_loader_size_is_rejected(self):
        from generation.skill_update import prepare_update, run_skill_update
        from generation.skills import MAX_LIBRARY_BYTES
        library = json.loads(json.dumps(LIBRARY))
        formatted_size = len(json.dumps(library, ensure_ascii=False, indent=2).encode('utf-8'))
        library['specialists'][1]['text'] += 'x' * (MAX_LIBRARY_BYTES - formatted_size - 80)
        self.make_generation(fail=True, library=library)
        source = prepare_update(self.generation, version=1)
        too_large = dict(ADDITION, addition='x' * 100)
        with RunStore(self.output, {'test': 1}, 1) as store:
            result = run_skill_update(store, self.client(store, lambda *args: response({'additions': [too_large]})), source)
            self.assertEqual(store.state['attempts'][0]['status'], 'rejected')
        self.assertEqual(result['status'], 'failed')
        self.assertFalse((self.output/'candidate-library.json').exists())

    def test_unknown_request_is_never_resent(self):
        from generation.skill_update import prepare_update, run_skill_update
        self.make_generation(fail=True)
        source = prepare_update(self.generation, version=1)
        def interrupt(*args):
            raise KeyboardInterrupt()
        with RunStore(self.output, {'test': 1}, 2) as store:
            with self.assertRaises(KeyboardInterrupt):
                run_skill_update(store, self.client(store, interrupt), source)
        with RunStore(self.output, {'test': 1}, 2, resume=True) as store:
            result = run_skill_update(store, self.client(store, lambda *args: self.fail('Unexpected network')), source)
            self.assertEqual(store.state['attempts'][0]['status'], 'unknown')
            self.assertEqual(len(store.state['attempts']), 1)
        self.assertEqual(result['status'], 'failed')
