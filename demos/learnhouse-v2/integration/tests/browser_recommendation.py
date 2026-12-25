"""独立浏览器验收。需 Python Playwright、Chromium 和 Node 的 esbuild、react、react-dom、@phosphor-icons/react。"""
import json
import os
from pathlib import Path
import subprocess
import unittest
from urllib.parse import urlsplit

import test_recommendation_closed_loop as loop


class BrowserTests(loop.ClosedLoopTests):
    async def test_textbook_prefill(self):
        from playwright.async_api import async_playwright
        from src.education.recommendation_import import _gap_detail
        from task3_textbook_fixtures import BRANCH, OR

        points = []
        async with self.sessions() as db:
            for code, label, template in [(BRANCH, '分支临界值', 'java.condition'), (OR, '或运算', 'java.boolean')]:
                row = await self.b.one(db, """INSERT INTO ea.knowledge_point(org_id,course_id,code,label,definition)
                    VALUES(1,10,:code,:label,CAST(:meta AS jsonb)) RETURNING id""",
                    code=code, label=label, meta=json.dumps(dict(practice_template_code=template)))
                points.append(str(row['id']))
            await db.commit()
        course = await self.request(self.teacher, '/courses/10')
        detail = _gap_detail(dict(concept_id=BRANCH, strategy='extension', v2=True))
        detail['knowledge_point_id'] = points[0]
        gap = dict(concept_ids=[BRANCH], details=[detail])
        script = self.root/'gap.js'
        subprocess.run(['node', str(Path(__file__).with_name('recommendation_browser.cjs')), str(script)],
                       check=True, timeout=60)
        pw = await self.enterAsyncContext(async_playwright())
        browser = await pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'), headless=True)
        self.addAsyncCleanup(browser.close)
        page = await browser.new_page()
        page.set_default_timeout(10000)

        async def serve(route):
            path = urlsplit(route.request.url).path
            if path == '/education/gap':
                html = ('<meta charset="utf-8"><div id="root"></div><script>window.course='
                        + json.dumps(course) + ';window.testGap=' + json.dumps(gap)
                        + '</script><script src="/bundle.js"></script>')
                return await route.fulfill(body=html, content_type='text/html')
            if path == '/bundle.js':
                return await route.fulfill(path=script, content_type='application/javascript')
            return await route.fulfill(json={'items': []})

        await page.route('**/*', serve)
        await page.goto('http://localhost/education/gap')
        await page.get_by_role('button', name='预填出题要求').click()
        self.assertEqual(await page.locator('textarea').input_value(), detail['requirement'])
        self.assertEqual(await page.locator('input[name=confirm_paid]').count(), 0)
        async with page.expect_request('**/generation-runs') as sent:
            await page.get_by_role('button', name='开始生成').click()
        payload = (await sent.value).post_data_json
        self.assertEqual(payload['knowledge_point_ids'], points)
        self.assertTrue(payload['extension_practice'])
        self.assertEqual(payload['budget_limit'], 0)
        # 使用页面实际提交的参数调用本地业务接口。
        task = await self.request(self.teacher, '/courses/10/generation-runs', payload, course['etag'])
        self.assertEqual(task['status'], 'succeeded')

    async def test_closed_loop(self):
        from playwright.async_api import async_playwright
        await self.submit(self.old)
        await self.recommend()
        script = self.root/'bundle.js'
        subprocess.run(['node',str(Path(__file__).with_name('recommendation_browser.cjs')),str(script)],
                       check=True,timeout=60)
        course = await self.request(self.teacher,'/courses/10')
        self.assertIs(course['allow_review'],False)
        errors = []
        origin = 'http://localhost'
        prefix = '/api/v1/education'
        pw = await self.enterAsyncContext(async_playwright())
        browser = await pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'), headless=True)
        self.addAsyncCleanup(browser.close)
        page = await browser.new_page()
        page.set_default_timeout(15000)
        page.on('pageerror',lambda error: errors.append(str(error)))

        async def serve(route):
            req = route.request
            url = urlsplit(req.url)
            if url.netloc != 'localhost':
                return await route.abort()
            if url.path == '/bundle.js':
                return await route.fulfill(path=script,content_type='application/javascript')
            if url.path.startswith('/education/'):
                html = ('<meta charset="utf-8"><div id="root"></div><script>window.course='
                        + json.dumps(course) + '</script><script src="/bundle.js"></script>')
                return await route.fulfill(body=html,content_type='text/html')
            if not url.path.startswith(prefix+'/'):
                return await route.fulfill(status=404)
            path = url.path[len(prefix):]
            data = req.post_data_json if req.post_data else None
            if path.endswith('/generation-runs'):
                self.assertNotIn('target_student_id',data)
                self.assertEqual(data['knowledge_point_ids'],[self.point])
            if path == '/courses/10/bindings':
                # 测试库没有上游 ORM，使用预置空作业承接新版本。
                self.assertIsNone(data['assignment_id'])
                self.assertIs(data['allow_review'],False)
                data['assignment_id'] = 21
            headers = {k:v for k,v in req.headers.items() if k in ('if-match','idempotency-key')}
            response = await self.client.request(req.method,path+('?' + url.query if url.query else ''),
                                                 json=data,headers=headers)
            if response.status_code >= 400:
                errors.append((path,response.status_code,response.text[:160]))
            await route.fulfill(status=response.status_code,body=response.content,content_type='application/json')

        await page.route('**/*',serve)
        async def click(name):
            await page.get_by_role('button',name=name,exact=True).click()

        self.actor = self.teacher
        try:
            await page.goto(origin+'/education/teacher/learning')
            await click('预填出题要求')
            self.assertEqual(await page.locator('input[name=confirm_paid]').count(), 0)
            await click('开始生成')
            await click('运行内容检查')
            await click('确认审核通过')
            await click('发布给班级')
            await click('布置作业')
            await page.wait_for_url('**/teacher/bindings/*')
            await page.goto(origin+'/education/teacher/learning')
            await click('重新匹配练习')
            await page.get_by_text('重新匹配练习',exact=True).wait_for(state='detached')
            self.assertNotIn('bank_gap',await self.request(self.teacher,self.base))
            self.actor = self.student
            course = await self.request(self.student,'/courses/10')
            before = await self.request(self.student,self.base)
            self.assertEqual(before['state'],'ready')
            await page.goto(origin+'/education/student/learning')
            links = page.get_by_role('link',name='打开推荐练习')
            await page.get_by_text('为什么推荐这道题',exact=True).nth(1).click()
            self.assertEqual(await page.get_by_text('查看作答依据',exact=False).count(), 0)
            self.assertNotIn('evidence_id', json.dumps(before))
            await links.nth(1).click()
            await page.get_by_text('本次推荐第 2 题',exact=True).wait_for()
            source = before['items'][1]['binding_id']
            await click('进入个人补练')
            await page.wait_for_url('**/student/attempts/*/1')
            await page.wait_for_function("document.activeElement.tagName === 'H3' && document.activeElement.textContent.includes('题目 1')")
            self.assertEqual(await page.locator('input[name="q1"]').count(), 0)
            await page.locator('input[name="q2"]').first.check()
            await click('保存草稿')
            await click('确认提交')
            await click('正式提交作答')
            await page.wait_for_url('**/student/submissions/*')
            await page.get_by_text('补练已评分',exact=True).wait_for()
            original = await self.request(self.student,'/bindings/'+source)
            self.assertEqual(original['own_submission_ids'], [])
            state = await self.request(self.student,'/courses/10/students/2/learning-state')
            self.assertNotEqual(state['profile_version_id'],before['profile_version_id'])
            await self.request(self.student,before['items'][1]['open_api_path'],expected=409)
            await page.get_by_role('link',name='查看补练后的变化').click()
            await page.get_by_text('补练后有什么变化', exact=True).wait_for()
            self.assertEqual(await page.get_by_role('button',name='查看原题',exact=False).count(), 0)
            await page.goto(origin+'/education/student/courses/10/assignments')
            await page.get_by_role('heading',name='个人补练 · 1',exact=True).wait_for()
            await page.get_by_role('link',name='查看补练',exact=True).wait_for()
            await page.get_by_text('已提交',exact=True).wait_for()
            sid = original['id']
            self.actor = self.teacher
            course = await self.request(self.teacher,'/courses/10')
            await page.goto(origin+'/education/teacher/courses/10/assignments')
            await page.get_by_role('heading',name='个人补练 · 1',exact=True).wait_for()
            await page.locator('a[href="/education/teacher/bindings/'+sid+'"]').click()
            await page.get_by_text('学生提交',exact=True).wait_for()
            await page.locator('a[href="/education/teacher/courses/10/learners/2"]').click()
            await page.get_by_text('补练后有什么变化',exact=True).wait_for()
            self.assertEqual(await page.locator('select').first.input_value(), '2')
            self.assertEqual(self.calls,1)
            self.assertFalse(errors, errors)
        except Exception:
            print(errors, (await page.locator('body').inner_text())[-400:])
            raise


if __name__ == '__main__':
    unittest.main()
