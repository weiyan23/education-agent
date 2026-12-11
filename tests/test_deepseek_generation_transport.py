import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from profiling.api_client import CachedChatClient


class DeepSeekGenerationTransportTests(unittest.TestCase):
    def test_non_thinking_is_limited_to_deepseek_generation_and_review(self):
        cases = (
            ('https://api.deepseek.com', 'deepseek-flash', 'generate_question', True),
            ('https://api.deepseek.com', 'deepseek-flash', 'review_question', True),
            ('https://api.deepseek.com/v1', 'deepseek-v4-pro', 'review_question', True),
            ('https://api.deepseek.com', 'deepseek-flash', 'recommend_direct', False),
            ('https://api.deepseek.com', 'deepseek-flash', 'update_generation_skill', False),
            ('https://offline.invalid', 'deepseek-flash', 'generate_question', False),
            ('https://api.deepseek.com.other.invalid', 'deepseek-flash', 'generate_question', False),
        )
        for base_url, model, stage, expected in cases:
            with self.subTest(url=base_url, model=model, stage=stage), TemporaryDirectory() as tmp:
                payloads = []

                def transport(url, key, payload, timeout):
                    payloads.append(payload)
                    return {'choices': [{'finish_reason': 'stop', 'message': {'content': '{"passed":true}'}}]}

                client = CachedChatClient(
                    base_url=base_url, api_key='fixture', model=model, cache_dir=tmp,
                    max_calls=1, max_tokens=6000, transport=transport,
                )
                self.assertEqual(client.complete_validated(stage, 'Return JSON', lambda value: None), {'passed': True})
                self.assertEqual(len(payloads), 1)
                self.assertEqual(payloads[0]['max_tokens'], 6000)
                self.assertEqual(payloads[0].get('thinking'), {'type': 'disabled'} if expected else None)
                stored = json.loads(next(Path(tmp).glob('*.json')).read_text(encoding='utf-8'))
                self.assertEqual(stored['request']['payload'], payloads[0])

    def test_truncated_json_is_still_rejected(self):
        def length_limited(*args):
            return {'choices': [{'finish_reason': 'length', 'message': {'content': '{"unfinished":'}}]}

        with TemporaryDirectory() as tmp:
            client = CachedChatClient(
                base_url='https://api.deepseek.com', api_key='fixture', model='deepseek-flash',
                cache_dir=tmp, transport=length_limited, max_calls=1,
            )
            with self.assertRaisesRegex(ValueError, 'Invalid or truncated model JSON'):
                client.complete_validated('generate_question', 'Return JSON', lambda value: None)
            self.assertEqual(client.calls, 1)
            self.assertEqual(list(Path(tmp).glob('*.json')), [])


if __name__ == '__main__':
    unittest.main()
