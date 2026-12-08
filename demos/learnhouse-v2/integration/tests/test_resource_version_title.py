import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

BUSINESS = Path(__file__).resolve().parents[2] / 'upstream/learnhouse/apps/api/src/education/business.py'


def load_business_function(name, **scope):
    tree = ast.parse(BUSINESS.read_text(encoding='utf-8'))
    function = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
    module = ast.Module(body=[function], type_ignores=[])
    exec(compile(module, str(BUSINESS), 'exec'), scope)
    return scope[name]


class ResourceVersionTitleTests(unittest.IsolatedAsyncioTestCase):
    async def test_version_summary_uses_selected_version_title(self):
        version_summary = load_business_function('version_summary', rows=AsyncMock(return_value=[]),
                                                 etag=str, clean=lambda value: value)
        version = dict.fromkeys(['id', 'resource_id', 'course_id', 'version', 'processing_state',
                                 'generation_mode', 'provenance', 'forced_review', 'content_hash', 'policy_version_id'])
        version.update(title='模板标题', kind='exercise', content={'title': '初测：三题'})
        summary, _, _ = await version_summary(None, version)
        self.assertEqual(summary['title'], '初测：三题')

    async def test_source_material_uses_cited_version_title(self):
        exercise = {
            'id': 'exercise-v1', 'version': 1, 'restricted_content': {}, 'source_manifest': {},
            'content': {'source_refs': [{'resource_version_id': 'textbook-v2', 'locator': '第 2 节',
                                         'content_hash': 'v2-hash'}]},
        }
        source = {
            'id': 'textbook-v2', 'resource_id': 'textbook', 'course_id': 20, 'version': 2,
            'title': '教材旧标题', 'content_hash': 'v2-hash',
            'content': {'title': '教材修订标题', 'body_text': '修订版正文'},
        }
        get_resource = load_business_function(
            'get_resource', one=AsyncMock(return_value={'id': 'exercise', 'course_id': 20, 'kind': 'exercise'}),
            must=lambda value: value, require_course=AsyncMock(), rows=AsyncMock(return_value=[exercise]),
            resource_version=AsyncMock(side_effect=[exercise, source]), allowed_class_ids=AsyncMock(return_value=[]),
            version_summary=AsyncMock(return_value=({'title': '练习'}, [], [])), etag=str, clean=lambda value: value,
        )

        detail = await get_resource(None, SimpleNamespace(org_id=1, role='teacher'), 'exercise')
        self.assertEqual(detail['source_materials'], [{
            'resource_id': 'textbook', 'resource_version_id': 'textbook-v2', 'version': 2,
            'title': '教材修订标题', 'locator': '第 2 节', 'content_hash': 'v2-hash', 'body_text': '修订版正文',
        }])


if __name__ == '__main__':
    unittest.main()
