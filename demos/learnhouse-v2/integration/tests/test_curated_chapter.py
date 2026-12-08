import json
import sys
import unittest
from pathlib import Path

DEMO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(DEMO / 'scripts'))
from import_java_chapter_demo import build_group


class CuratedChapterTests(unittest.TestCase):
    def test_each_group_preserves_three_questions_and_source(self):
        artifact = json.loads((DEMO / 'deliverables/03-demo/java-conditionals-curated-exercises.json').read_text(encoding='utf-8'))
        self.assertEqual(len(artifact['groups']), 2)
        for group in artifact['groups']:
            content, restricted = build_group(group, 'knowledge-id', 'source-version', 'source-hash')
            self.assertEqual(len(content['questions']), 3)
            self.assertEqual([q['item_id'] for q in content['questions']], ['q1', 'q2', 'q3'])
            self.assertEqual([a['item_id'] for a in restricted['answers']], ['q1', 'q2', 'q3'])
            self.assertEqual(content['source_refs'][0]['resource_version_id'], 'source-version')
            self.assertTrue(all(q['knowledge_point_ids'] == ['knowledge-id'] for q in content['questions']))
            self.assertTrue(all(a['value'] and a['rationale'] for a in restricted['answers']))
            self.assertNotIn('reference_code', json.dumps(content, ensure_ascii=False))


if __name__ == '__main__':
    unittest.main()
