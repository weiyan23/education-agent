import unittest

from generation.workflow import InsufficientGenerationCalls, generation_call_limit


class GenerationCallBudgetTests(unittest.TestCase):
    def test_scoped_limit_does_not_inherit_the_recommendation_limit(self):
        settings = {'ZZZ_MAX_CALLS': '1', 'ZZZ_GENERATION_MAX_CALLS': '8'}
        self.assertEqual(generation_call_limit(settings, 8), 8)
        self.assertEqual(generation_call_limit(settings, 4), 4)
        self.assertEqual(generation_call_limit(settings, 10), 8)
        self.assertEqual(settings['ZZZ_MAX_CALLS'], '1')

    def test_a_draft_without_a_review_is_rejected_at_preflight(self):
        for settings, requested in (({'ZZZ_MAX_CALLS': '1'}, 8), ({'ZZZ_GENERATION_MAX_CALLS': '8'}, 1)):
            with self.subTest(settings=settings, requested=requested):
                with self.assertRaises(InsufficientGenerationCalls):
                    generation_call_limit(settings, requested)

    def test_existing_shared_limit_remains_a_fallback(self):
        self.assertEqual(generation_call_limit({'ZZZ_MAX_CALLS': '3'}, 8), 3)
        self.assertEqual(generation_call_limit({}, 4), 4)
