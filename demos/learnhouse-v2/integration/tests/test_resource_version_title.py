import ast
from pathlib import Path
import unittest

BUSINESS = Path(__file__).resolve().parents[2] / 'upstream/learnhouse/apps/api/src/education/business.py'


class ResourceVersionTitleTests(unittest.IsolatedAsyncioTestCase):
    async def test_version_summary_uses_selected_version_title(self):
        tree = ast.parse(BUSINESS.read_text(encoding='utf-8'))
        function = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'version_summary')
        async def rows(*args, **kwargs):
            return []
        scope = {'rows': rows, 'etag': str, 'clean': lambda x: x}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])), str(BUSINESS), 'exec'), scope)
        version = dict.fromkeys(['id', 'resource_id', 'course_id', 'version', 'processing_state',
                                 'generation_mode', 'provenance', 'forced_review', 'content_hash', 'policy_version_id'])
        version.update(title='模板标题', kind='exercise', content={'title': '初测：三题'})
        summary, _, _ = await scope['version_summary'](None, version)
        self.assertEqual(summary['title'], '初测：三题')


if __name__ == '__main__':
    unittest.main()
