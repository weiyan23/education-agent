"""PDF to individual practice using temporary PostgreSQL, no paid API or Java execution."""
import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

import test_three_student_rounds as rounds


COURSE = rounds.COURSE
DEMO = Path(__file__).resolve().parents[2] / 'deliverables/03-demo'


@unittest.skipUnless(rounds.loop.qa.DEPS, '需隔离 PostgreSQL')
class TextbookRounds(unittest.IsolatedAsyncioTestCase):
    request = rounds.ThreeStudentRounds.request
    submit = rounds.ThreeStudentRounds.submit
    recommend = rounds.ThreeStudentRounds.recommend

    async def asyncSetUp(self):
        await rounds.ThreeStudentRounds.asyncSetUp(self)
        from src.education import textbook_routes as books
        app = self.client._transport.app
        app.include_router(books.router)
        self.enterContext(patch.object(books, 'get_db_session', app.dependency_overrides[books.get_db_session]))
        async with self.sessions() as db:
            await self.b.execute(db, """INSERT INTO public.assignment(id,course_id,org_id,title)
                VALUES(23,10,1,'计费'),(24,10,1,'调度')""")
            await db.commit()

    async def textbook(self):
        url = COURSE + '/textbooks'
        pdf = (DEMO / 'think-java-5.pdf').read_bytes()
        result = await self.request(self.teacher, url, dict(title='条件与逻辑', pdf_base64=base64.b64encode(pdf).decode()))
        path = url + '/' + result['id']
        ready = await self.request(self.teacher, path)
        self.assertEqual(ready['status'], 'ready')
        for suffix in ('', '/export', '/pdf', '/pages/1'):
            await self.request(self.student, path + suffix, expected=403)
        await self.request(self.teacher, path + '/actions', dict(action='extract', start=1, end=4, mode='saved'), ready['etag'])
        page = await self.request(self.teacher, path)
        self.assertEqual((page['total'], len(page['items'])), (35, 20))
        self.assertEqual(len((await self.request(self.teacher, path+'?page=2'))['items']), 15)
        rows = (await self.request(self.teacher, path+'/export'))['items']
        for item in [r for r in rows if not r['verified']]:
            form = {k:item[k] for k in ('id','page','paragraph','name','quote','description')}
            page = await self.request(self.teacher, path+'/actions', dict(action='edit', **form), page['etag'])
            await self.request(self.teacher, path+'/actions', dict(action='confirm', id=item['id']), page['etag'], 422)
        expected = ['关系表达式','逻辑或','分支判断顺序','温度分档覆盖']
        for name in expected:
            row = next(x for x in rows if x['name'] == name)
            page = await self.request(self.teacher, path+'/actions', dict(action='confirm', id=row['id']), page['etag'])
        confirmed = (await self.request(self.teacher, path+'/export'))['confirmed']
        self.points = [next(r for r in confirmed if r['name'] == name) for name in expected]
        self.source = page['source_version_id']
        self.assertEqual(page['pending_count'], 31)
        self.assertEqual(len(set(p['knowledge_point_id'] for p in self.points)), 4)
        self.assertTrue(all(p['code'].startswith('textbook.') for p in self.points))
        return path

    async def make(self, template, indices):
        from textbook_generation import PLAN
        pts = [self.points[i] for i in indices]
        selection = {x['knowledge_point_id']:x['id'] for x in pts}
        data = dict(policy_version_id=self.policy, knowledge_point_ids=list(selection),
                    textbook_selection=selection, source_version_id=self.source, mode='rule_template',
                    requirement='教材练习', budget_limit=0, max_attempts=1)
        if template:
            data.update(textbook_practice=template)
        else:
            data.update(assessment=PLAN, saved_assessment='textbook-luna')
        task = await self.request(self.teacher, COURSE+'/generation-runs', data, self.tag)
        path = '/resources/'+task['result_refs']['resource_id']
        await self.request(self.student, path, expected=403)
        draft = await self.request(self.teacher, path)
        material, = draft['source_materials']
        self.assertEqual(material['resource_version_id'], self.source)
        for fragment in ('t <= -20','t < 0','三个条件互斥'):
            self.assertIn(fragment, material['body_text'])
        self.assertEqual(draft['content']['knowledge_point_ids'], list(selection))
        return draft

    async def publish(self, draft):
        version = draft['version']
        path = '/resource-versions/' + version['id']
        tag = version['etag']
        check = await self.request(self.teacher, path+'/checks',
            dict(check_kind='deterministic', policy_version_id=self.policy), tag)
        self.assertEqual(check['verdict'], 'pass', check)
        review = await self.request(self.teacher, path+'/checks', dict(
            check_kind='human_review', policy_version_id=self.policy, validation_id=check['id'],
            verdict='approve', reason='合成教师独立核对原文与四题评分标准'), tag)
        return await self.request(self.teacher, path+'/publication-events', dict(
            action='publish', usergroup_id=11, expected_event_no=0, previous_event_id=None,
            validation_id=check['id'], review_id=review['id'], policy_version_id=self.policy, reason='仅限隔离验收'), tag)

    async def assign(self, draft, aid, event=None):
        event = event or await self.publish(draft)
        questions = draft['content']['questions']
        criteria = [dict(criterion_id=q['item_id'],item_id=q['item_id'],description=q['rubric'],
            maximum_score=q['maximum_score'],knowledge_point_ids=q['knowledge_point_ids']) for q in questions]
        now = datetime.now(timezone.utc)
        binding = await self.request(self.teacher, COURSE+'/bindings',dict(
            assignment_id=aid,title=draft['content']['title'], description='隔离验收',
            resource_version_id=draft['version']['id'],rubric_version_id=None,
            new_rubric=dict(criteria=criteria,maximum_score=sum(q['maximum_score'] for q in questions)),
            policy_version_id=self.policy,publication_event_id=event['id'],usergroup_id=11,
            opens_at=(now-timedelta(minutes=1)).isoformat(),due_at=(now+timedelta(days=1)).isoformat(),
            max_attempts=1,answer_release='after_effective',allow_review=False),self.tag)
        return binding['id'], {r['item_id']:r['value'] for r in draft['restricted_content']['answers']}

    async def grade(self, sid, scores, previous=None, issue=None):
        path = '/submissions/'+sid
        revision = previous['revision'] if previous else 0
        tag = self.b.etag(revision)
        rows = [dict(item_id=f'q{i}', score=n, feedback='正确') for i,n in enumerate(scores,1)]
        if issue == 'or':
            rows[1].update(feedback='误认为两个条件要同时成立', misconception='混淆逻辑或与逻辑与')
        if issue == 'format':
            rows[-1].update(feedback='仅输出格式错误')
        if issue == 'boundary':
            rows[-1].update(feedback='分段条件遗漏等号', boundary_issue='分档临界点未包含等号')
        evaluation = await self.request(self.teacher,path+'/evaluations',dict(
            source='teacher',maximum_score=20 if len(scores)==4 else 10,score=sum(scores),
            feedback='逐题核对',reason='合成教师评分',item_scores=rows,based_on_ai_evaluation_id=None),tag)
        return await self.request(self.teacher,path+'/grade-revisions',dict(
            evaluation_id=evaluation['id'], expected_version=revision,
            supersedes_id=previous['id'] if previous else None,reason='模拟批阅'),tag)

    async def test_pagination_selection_and_deduplication(self):
        from src.education import textbook_review
        path = await self.textbook()
        info = await self.request(self.teacher,path)
        url = path+'/actions'
        # Replace only the import results with a large synthetic page set.
        book = dict(title='三章分页样例',start=1,end=3,version='a'*64,status='pending',progress=100,
                    chapters=[dict(title=f'第{i}章',start=i,end=i) for i in (1,2,3)],
                    pages=[dict(page=i,paragraphs=[dict(number=1,text='分页验收原文')]) for i in (1,2,3)])
        items = []
        for i in range(121):
            items.append(textbook_review.locate(book, dict(name=f'测试概念{i}',description='分页',
                page=min(3,1+i//41),paragraph=1,quote='分页验收原文')))
        book['items'] = items
        async with self.sessions() as db:
            await self.b.execute(db, """INSERT INTO ea.knowledge_point(org_id,course_id,label,code)
                SELECT 1,10,'测试概念'||n,'page.'||n FROM generate_series(0,120) n""")
            from src.education import textbook_routes
            points = await textbook_routes.points(db,self.teacher,10)
            textbook_review.suggest(book,points)
            await self.b.execute(db,'UPDATE ea.task_run SET result_refs=CAST(:refs AS jsonb) WHERE id=:id',
                                 refs=self.b.canonical(book),id=info['id'])
            await db.commit()
        for size, pages, count in [(20,7,1),(50,3,21),(100,2,21)]:
            last = await self.request(self.teacher,f'{path}?page={pages}&size={size}')
            self.assertEqual((last['total'],len(last['items'])),(121,count))
        chosen = [items[i]['id'] for i in (0,1,20)]
        await self.request(self.teacher,url,dict(action='batch',ids=chosen,chapter=2),last['etag'],422)
        await self.request(self.teacher,url,dict(action='batch',ids=chosen,chapter=1),last['etag'])
        await self.request(self.teacher,url,dict(action='batch',ids=chosen,chapter=1),last['etag'],409)
        exported = await self.request(self.teacher,path+'/export')
        self.assertEqual([x['id'] for x in exported['confirmed']],chosen)
        # Check another chapter independently with six safe items, two new names,
        # one ambiguous alias and one unresolved quote.
        other = items[41:51]
        other[6]['name'], other[7]['name'] = '新概念一', '新概念二'
        other[8]['name'] = items[0]['name']
        other[9]['verified'] = False
        book['items'] = items[:41] + other + items[82:]
        textbook_review.suggest(book,points)
        self.assertEqual(len(textbook_review.eligible(book['items'], dict(chapter=2))),6)
        async with self.sessions() as db:
            await self.b.execute(db,'UPDATE ea.task_run SET result_refs=CAST(:refs AS jsonb) WHERE id=:id',
                                 refs=self.b.canonical(book),id=info['id'])
            await db.commit()
        before = await self.request(self.teacher,path+'?chapter=2')
        self.assertEqual((before['filtered_count'],before['eligible_count']),(10,6))
        await self.request(self.teacher,url,dict(action='batch',chapter=2),before['etag'])
        after = await self.request(self.teacher,path+'?chapter=2')
        self.assertEqual(after['filtered_count'],4)
        self.assertEqual((await self.request(self.teacher,path+'?chapter=3'))['filtered_count'],39)

    async def test_alias_and_offline_recovery(self):
        path = await self.textbook()
        url = path + '/actions'
        detail = await self.request(self.teacher, path)
        logical = self.points[1]
        and_row = next(r for r in (await self.request(self.teacher, path+'/export'))['items'] if r['name']=='逻辑与')
        await self.request(self.teacher, url, dict(action='merge',id=and_row['id'],target_id=logical['id']),
                           detail['etag'],422)
        alias = dict(name='或运算', description='判断逻辑或', page=logical['page'],
                     paragraph=logical['paragraph'], quote=logical['quote'])
        detail = await self.request(self.teacher,url,dict(action='add',**alias),detail['etag'])
        row = (await self.request(self.teacher,path+'/export'))['items'][-1]
        merged = await self.request(self.teacher,url,dict(action='merge',id=row['id'],target_id=logical['id']),detail['etag'])
        self.assertNotEqual(merged['source_version_id'],self.source)
        detail = await self.request(self.teacher,url,dict(action='add',**alias),merged['etag'])
        updated = (await self.request(self.teacher,path+'/export'))['items'][-1]
        self.assertEqual(updated['match_id'],logical['knowledge_point_id'])
        view = await self.request(self.teacher, COURSE+'/students/2/learning-state')
        canonical, = [p for p in view['knowledge_point_catalog'] if p['id'] == logical['knowledge_point_id']]
        self.assertEqual(canonical['code'], logical['code'])
        self.assertIn('或运算', canonical['aliases'])
        self.assertEqual(updated['status'],'pending')
        await self.request(self.teacher,url,dict(action='confirm',id=updated['id']),detail['etag'],422)
        await self.request(self.teacher,url,dict(action='batch',ids=[updated['id']]),merged['etag'],409)
        # Original snapshot still supports the earlier draft after a later merge.
        await self.make(None, range(4))
        async with self.sessions() as db:
            await self.b.execute(db, """UPDATE ea.task_run SET status='running',completed_at=NULL,
                lease_until=now()-interval '1 second',result_refs=jsonb_build_object(
                'title','中断的本地导入','version',result_refs->>'version','progress',5,
                'status','parsing','items','[]'::jsonb) WHERE id=:id""",id=detail['id'])
            await db.commit()
        abandoned = await self.request(self.teacher,path)
        self.assertTrue(abandoned['can_resume'])
        await self.request(self.teacher,url,dict(action='resume'),abandoned['etag'])
        recovered = await self.request(self.teacher,path)
        self.assertEqual((recovered['page_count'],recovered['status']),(4,'ready'))
        await self.request(self.teacher,url,dict(action='resume'),recovered['etag'],409)
        async with self.sessions() as db:
            await self.b.execute(db, """UPDATE ea.task_run SET status='running',completed_at=NULL,
                lease_until=now()-interval '1 second',result_refs=result_refs ||
                '{"mode":"live","status":"parsing"}'::jsonb WHERE id=:id""",id=detail['id'])
            await db.commit()
        unknown = await self.request(self.teacher,path)
        self.assertFalse(unknown['can_resume'])
        await self.request(self.teacher,url,dict(action='resume'),unknown['etag'],409)

    async def test_textbook_to_individual_practice(self):
        await self.textbook()
        self.initial = await self.assign(await self.make(None,range(4)),21)
        logic = await self.assign(await self.make('logic_or',[1]),22)
        fee = await self.assign(await self.make('weight_fee',[3]),23)
        views = {}
        for uid, scores, issue, index in [(2,[2,0,4,10],'or',1),(3,[2,4,4,6],'boundary',3),(4,[2,4,4,10],None,2)]:
            sid = await self.submit(uid,self.initial)
            await self.grade(sid,scores,issue=issue)
            # Offline model double sees the persisted profile only, not the expected result or student.
            path = f'{COURSE}/students/{uid}/learning-state'
            state = await self.request(self.teacher, path)
            concepts = state['profile_dimensions']['knowledge_mastery']['concepts']
            weak = [code for code, kp in concepts.items() if kp['counts']['Bad']]
            if not weak:
                weak = [code for code, kp in concepts.items() if 'short_answer' in kp['by_question_type']]
            concept, = weak
            view, teacher, need = await self.recommend(uid,1,concept)
            point = self.points[index]
            self.assertEqual(need['knowledge_point_id'], point['knowledge_point_id'])
            self.assertEqual(need['concept_id'],point['code'])
            mastery = teacher['profile_dimensions']['knowledge_mastery']['concepts']
            # 画像也列出课程中尚未作答的考点，只比较有本轮作答的四项。
            self.assertEqual({c for c, row in mastery.items() if sum(row['counts'].values())},
                             {p['code'] for p in self.points})
            catalog = {k['code']: k['id'] for k in teacher['knowledge_point_catalog']}
            for p in self.points:
                self.assertEqual(catalog[p['code']], p['knowledge_point_id'])
                self.assertEqual(mastery[p['code']]['knowledge_point_id'], p['knowledge_point_id'])
            for c in set(mastery).difference(p['code'] for p in self.points):
                self.assertEqual(mastery[c]['state'], 'unknown')
                self.assertEqual(mastery[c]['evidence_ids'], [])
            views[uid] = view
        self.assertEqual(views[4]['state'],'deferred')
        url = COURSE+'/students/4/recommendations'
        rematch = url+'/'+views[4]['id']+'/rematch'
        robot = await self.make('robot',[1,2])
        self.assertFalse((await self.request(self.teacher, rematch, {}))['updated'])
        event = await self.publish(robot)
        self.assertFalse((await self.request(self.teacher, rematch, {}))['updated'])
        extra = await self.assign(robot,24,event)
        self.assertTrue((await self.request(self.teacher, rematch, {}))['updated'])
        views[4] = await self.request(self.students[4],url)
        for uid, sheet in [(2,logic),(3,fee),(4,extra)]:
            primary, = [x for x in views[uid]['items'] if x['practice']['primary']]
            self.assertEqual(primary['binding_id'],sheet[0])
            student = self.students[uid]
            opened = await self.request(student,primary['open_api_path'])
            self.assertTrue(opened['personal_available'])
            draft = await self.request(student,'/bindings/'+sheet[0]+'/attempts',dict(
                recipient_id=opened['recipient']['id'],personal_practice=True,recommended_item_id='q1',
                recommendation_id=views[uid]['id'],recommendation_rank=primary['practice']['rank']),opened['etag'])
            self.assertNotEqual(draft['binding_id'],sheet[0])
            path = '/attempts/'+draft['id']
            value = sheet[1]['q1']
            if uid == 3:
                value = value.replace('weight <= 3','weight < 3')
            saved = await self.request(student,path+'/draft',dict(expected_version=0,
                draft=dict(answers=[dict(item_id='q1',value=value)])),draft['etag'],method='PUT')
            receipt = await self.request(student,path+'/submissions',dict(
                answer_hash=saved['draft_hash'],expected_version=saved['draft_revision']),saved['etag'])
            sid = receipt['submission_id']
            learning = f'{COURSE}/students/{uid}/learning-state'
            if uid == 3:
                initial = await self.grade(sid,[10])
                self.assertEqual((await self.request(self.teacher,learning))['practice_outcomes'][0]['status'],'improved')
                corrected = await self.grade(sid,[8],initial,'boundary')  # 仅漏掉 3 千克，按量规扣 2 分。
            if uid == 4:
                await self.grade(sid,[10])
            after = await self.request(self.teacher,learning)
            result = (await self.request(student,learning))['practice_outcomes']
            self.assertFalse(any('before' in x or 'evidence_id' in x for x in result))
            self.assertNotEqual(after['profile_version_id'],views[uid]['profile_version_id'])
            if uid == 2:
                self.assertEqual(result[0]['status'],'improved')
            elif uid == 3:
                self.assertEqual(result[0]['status'],'recurring')
                self.assertEqual(after['practice_outcomes'][0]['after']['score'], 8)
                await self.grade(sid,[8],corrected,'format')
                revised = await self.request(self.teacher,learning)
                self.assertNotEqual(revised['profile_version_id'],after['profile_version_id'])
                self.assertEqual(revised['profile_dimensions']['learning_behavior']['submission_count'],2)
                latest, = revised['practice_outcomes']
                self.assertEqual(latest['status'],'inconclusive')
                self.assertIn('输出格式', latest['suggestion'])
                self.assertEqual(latest['knowledge_point_id'],self.points[3]['knowledge_point_id'])
                self.assertEqual(latest['after']['score'],8)
            else:
                self.assertFalse(any(x['status']=='improved' for x in result))
            self.assertEqual((await self.request(student,'/bindings/'+sheet[0]))['own_submission_ids'],[])
