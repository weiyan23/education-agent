"""Skill integration tests use local responses; never contact the service or Java."""
from contextlib import redirect_stdout
from copy import deepcopy
import inspect
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from generation import workflow
from profiling.api_client import CachedChatClient
from profiling.run_store import RunStore, RecordedTransport, fingerprint
from test_generation import request, question, review
from test_recommendation_comparison import response


def selection():
    from generation.skills import load_skill_selection
    return load_skill_selection(['a'], profile='assistant-v1')


class GenerationSkillFlowTests(unittest.TestCase):
    def require_interface(self):
        self.assertIn('skill_selection', inspect.signature(workflow.model_input).parameters)
        self.assertIn('skill_selection', inspect.signature(workflow.run_generation).parameters)

    def test_skill_in_generation_and_revision_but_not_independent_review(self):
        self.require_interface()
        req = request(); original = deepcopy(req); chosen = selection(); q = question()
        for feedback in (None, {'previous_question': q, 'review': review(q)}):
            messages = workflow.model_input(req, feedback=feedback, skill_selection=chosen)
            self.assertIn(chosen['text'], messages[0]['content'])
            self.assertEqual(json.loads(messages[1]['content'])['request'], req)
        judged = workflow.model_input(req, q=q, skill_selection=chosen)
        self.assertEqual(judged, workflow.model_input(req, q=q))
        self.assertEqual(req, original)

    def test_selection_is_saved_reused_and_cannot_be_changed_on_resume(self):
        self.require_interface()
        chosen = selection(); q = question(); bad = review(q)
        bad['checks'][0]['status'] = 'fail'
        q2 = dict(q, title='修订题'); values = iter([q, bad, q2, review(q2)]); seen = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def make_client(store, transport):
                return CachedChatClient(base_url='https://example.com/v1', api_key='fake', model='test',
                    cache_dir=root/'cache', max_calls=8, transport=RecordedTransport(store, transport),
                    event_sink=store.api_event)
            def transport(url, key, payload, timeout):
                seen.append(payload['messages']); return response(next(values))
            with RunStore(root/'run', {'test': 'skill-flow'}, 8) as store:
                result = workflow.run_generation(store, make_client(store, transport), request(), skill_selection=chosen)
                self.assertEqual(store.state['generation_round']['skill_selection_sha256'], fingerprint(chosen))
            self.assertEqual(result['skill_selection'], chosen)
            self.assertEqual(json.loads((root/'run/skill-selection.json').read_text(encoding='utf-8')), chosen)
            self.assertEqual(json.loads((root/'run/request.json').read_text(encoding='utf-8')), request())
            self.assertEqual(len(seen), 4)
            self.assertIn(chosen['text'], seen[0][0]['content'])
            self.assertIn(chosen['text'], seen[2][0]['content'])
            self.assertNotIn(chosen['text'], seen[1][0]['content'])
            with RunStore(root/'run', {'test': 'skill-flow'}, 8, resume=True) as store:
                again = workflow.run_generation(store, make_client(store, lambda *a: self.fail('network')),
                    request(), skill_selection=chosen)
            self.assertEqual(result, again)
            from generation.skills import load_skill_selection
            other = load_skill_selection(['a'], profile='wiki-v1')
            with RunStore(root/'run', {'test': 'skill-flow'}, 8, resume=True) as store:
                with self.assertRaisesRegex(ValueError, 'Skill|skill'):
                    workflow.run_generation(store, make_client(store, lambda *a: self.fail('network')),
                        request(), skill_selection=other)

    def test_explicit_none_preserves_original_model_inputs(self):
        self.require_interface()
        from generation.skills import load_skill_selection
        chosen = load_skill_selection(['a'], profile='none')
        self.assertEqual(workflow.model_input(request(), skill_selection=chosen), workflow.model_input(request()))

    def test_cli_preview_shows_default_and_does_not_read_credentials_or_create_run(self):
        import generate_question as cli
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)/'no-run'; buf = io.StringIO()
            argv = ['generate_question.py', '--student', 'offline', '--scope', 'java.numeric_range',
                    '--targets', 'java.numeric_range', '--requirement', '检查整数范围', '--output', str(output)]
            with (patch.object(sys, 'argv', argv),
                  patch.object(cli, 'read_env', side_effect=AssertionError('credentials')),
                  redirect_stdout(buf)):
                cli.main()
            report = json.loads(buf.getvalue())
            self.assertIn('skill_selection', report)
            self.assertEqual(report['skill_selection']['profile'], 'numeric-checked-v1')
            self.assertEqual(report['skill_selection']['selected_skill_ids'], ['numeric'])
            self.assertFalse(output.exists())

    def test_updater_has_dedicated_model_stage_and_business_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen = []
            def transport(url, key, payload, timeout):
                seen.append(payload); return response({'additions': []})
            client = CachedChatClient(base_url='https://example.com/v1', api_key='fake', model='gpt-5.6-luna',
                cache_dir=tmp, max_calls=2, transport=transport)
            try:
                result = client.complete_validated('update_generation_skill', '只增补必要条款',
                    lambda v: self.assertEqual(v, {'additions': []}))
            except ValueError as exc:
                self.fail('Dedicated update stage is missing: '+str(exc))
            self.assertEqual(result, {'additions': []})
            self.assertEqual(client.events[-1]['stage'], 'update_generation_skill')
            self.assertEqual(seen[0]['reasoning_effort'], 'low')
            with self.assertRaises(ValueError): client.complete('update_generation_skill', 'requires validator')


if __name__ == '__main__':
    unittest.main()
