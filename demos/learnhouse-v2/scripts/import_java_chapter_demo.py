"""Prepare the reviewed chapter demo as teacher-owned drafts, without model calls.

The command never publishes, assigns, approves, or runs Java. It uses the
existing rule-template entrance solely to obtain a versioned exercise shell;
the next version is explicitly marked as teacher-edited curated content.
"""
from __future__ import annotations

import argparse
from getpass import getpass
from http.cookiejar import CookieJar
import json
from pathlib import Path
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MATERIAL = ROOT / 'deliverables/03-demo/java-conditionals-teaching-text.md'
EXERCISES = ROOT / 'deliverables/03-demo/java-conditionals-curated-exercises.json'
PREFIX = '/api/v1/education'


def build_group(group, knowledge_id, source_version, source_hash):
    questions, answers = [], []
    for q in group['questions']:
        questions.append({k: q[k] for k in ('item_id', 'type', 'language', 'maximum_score', 'prompt')}
                         | {'knowledge_point_ids': [knowledge_id]})
        answers.append({'item_id': q['item_id'], 'value': q['reference_code'], 'rationale': q['explanation']})
    content = {'title': group['title'], 'body_text': '每题独立输入、独立输出；请分别提交每题的 Java 程序文本。',
               'questions': questions, 'knowledge_point_ids': [knowledge_id],
               'source_refs': [{'resource_version_id': source_version, 'locator': 'Think Java 第二版第 5 章',
                                'content_hash': source_hash}]}
    restricted = {'answers': answers, 'grading_notes': '本题组由模型候选和人工修订整理，原演示经乐磊钧审核。当前课程仍须由教师核对并审核发布。'}
    return content, restricted


class LocalClient:
    def __init__(self, base):
        self.base = base.rstrip('/')
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

    def call(self, method, path, body=None, *, etag=None, form=False):
        headers = {}
        if method != 'GET':
            headers['Origin'] = 'http://localhost:3300'
            headers['Idempotency-Key'] = 'chapter-import-' + uuid4().hex
        if etag is not None:
            headers['If-Match'] = etag
        data = None
        if body is not None:
            data = (urlencode(body) if form else json.dumps(body, ensure_ascii=False)).encode('utf-8')
            headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
        with self.opener.open(Request(self.base + path, data=data, headers=headers, method=method), timeout=30) as response:
            return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8138')
    parser.add_argument('--course-id', type=int)
    parser.add_argument('--email')
    parser.add_argument('--title-prefix', default='', help='可选名称前缀，如“验收演示”')
    parser.add_argument('--execute', action='store_true', help='明确创建课程资料和两份待审核题组')
    args = parser.parse_args()
    url = urlparse(args.base_url)
    if url.scheme != 'http' or url.hostname not in ('127.0.0.1', 'localhost') or url.path not in ('', '/'):
        parser.error('仅支持本地隔离 V2 服务')
    artifact = json.loads(EXERCISES.read_text(encoding='utf-8'))
    if not args.execute:
        print('预览：一份 Think Java 第 5 章中文改编资料；两组各三题，均创建为待审核草稿。')
        print('不调用模型、不执行 Java、不审核、不发布、不布置。')
        return
    if not args.course_id or not args.email:
        parser.error('--execute 需要 --course-id 和 --email')
    client = LocalClient(args.base_url)
    client.call('POST', '/api/v1/auth/login', {'username': args.email, 'password': getpass('教师密码（不回显）：'), 'org_slug': 'default'}, form=True)
    course_path = PREFIX + '/courses/' + str(args.course_id)
    course = client.call('GET', course_path)
    points = {p['code']: p['id'] for p in course['knowledge_points']}
    if not {'java.boolean', 'java.condition'} <= points.keys():
        raise RuntimeError('课程须已有 java.boolean 和 java.condition 知识点')
    policy = course['policy_version_id']
    source = client.call('POST', course_path + '/resources', {'kind': 'source_text',
        'title': args.title_prefix + 'Think Java 第 5 章：条件与逻辑（中文教学改编）', 'text': MATERIAL.read_text(encoding='utf-8'),
        'policy_version_id': policy, 'knowledge_point_ids': [points['java.boolean'], points['java.condition']]}, etag=course['etag'])
    print('资料草稿：', source['resource_id'], flush=True)
    source_version = source['resource_version_id']
    source_resource = client.call('GET', PREFIX + '/resources/' + source['resource_id'])
    source_hash = source_resource['version']['content_hash']
    for group in artifact['groups']:
        course = client.call('GET', course_path)
        task = client.call('POST', course_path + '/generation-runs', {'source_version_id': source_version,
            'policy_version_id': policy, 'knowledge_point_ids': [points['java.condition']], 'mode': 'rule_template',
            'requirement': '创建供教师编辑的课程演示题组草稿', 'budget_limit': 0, 'max_attempts': 1}, etag=course['etag'])
        rid = task['result_refs']['resource_id']
        print('题组原始模板：', rid, flush=True)
        current = client.call('GET', PREFIX + '/resources/' + rid)
        content, restricted = build_group(group, points['java.condition'], source_version, source_hash)
        content['title'] = args.title_prefix + content['title']
        version = client.call('POST', PREFIX + '/resources/' + rid + '/versions', {'expected_version': current['version']['version'],
            'policy_version_id': policy, 'content': content, 'restricted_content': restricted,
            'reason': '整理经审核的本地演示题组；当前课程需重新审核。'}, etag=current['etag'])
        print('待教师审核：', group['title'], '资源', rid, '版本', version['resource_version_id'], flush=True)
    print('完成草稿准备。请在教师页面逐份检查、审核、发布，再布置给指定班级。')


if __name__ == '__main__':
    main()
