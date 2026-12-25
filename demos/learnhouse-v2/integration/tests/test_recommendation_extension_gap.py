"""通过真实教师 API 给进阶生补题，不调用模型、不执行学生 Java。"""
from datetime import datetime, timedelta, timezone
import json
import os
import unittest
from unittest.mock import patch
from task3_textbook_fixtures import BRANCH, OR

import test_three_student_rounds as rounds


@unittest.skipUnless(rounds.loop.qa.DEPS, '需要隔离 PostgreSQL 和 V2 API 测试依赖')
class ExtensionGapTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = rounds.ThreeStudentRounds.asyncSetUp
    request = rounds.ThreeStudentRounds.request
    prepare = rounds.ThreeStudentRounds.prepare
    submit = rounds.ThreeStudentRounds.submit
    grade = rounds.ThreeStudentRounds.grade
    recommend = rounds.ThreeStudentRounds.recommend

    async def make_draft(self, options, *, status=200):
        data = dict(self.common, source_version_id=self.source, mode='rule_template', max_attempts=1,
                    requirement='Java 补充练习', budget_limit=0)
        data.update(options)
        task = await self.request(self.teacher, '/courses/10/generation-runs', data, self.tag, status)
        if status != 200:
            return
        self.assertEqual(task['status'], 'succeeded')
        path = '/resources/' + task['result_refs']['resource_id']
        await self.request(self.students[4], path, expected=403)
        draft = await self.request(self.teacher, path)
        version = draft['version']
        self.assertTrue(version['forced_review'])
        path = '/resource-versions/' + version['id']
        check = await self.request(self.teacher, path + '/checks', dict(
            check_kind='deterministic', policy_version_id=self.policy), version['etag'])
        self.assertEqual(check['verdict'], 'pass', check)
        return draft, path, check

    async def test_focused_templates_and_invalid_requests(self):
        for focus in ('boundary_condition', 'boundary_omission', 'syntax_error', 'output_format_error'):
            draft, _, _ = await self.make_draft(dict(practice_focus=focus))
            q, = draft['content']['questions']
            self.assertEqual(q['type'], 'code_text')
            self.assertEqual(q['difficulty'], 'standard')
            self.assertEqual(q['error_tags'], ['boundary_omission' if focus == 'boundary_condition' else focus])
        for invalid in (dict(extension_practice=True), dict(extension_practice=True, practice_focus='syntax_error'),
                        dict(assessment={}, extension_practice=True),
                        dict(foundation_practice=True, practice_focus='boundary_omission')):
            await self.make_draft(invalid, status=422)

    async def test_extension_gap_receives_approved_composite_without_model_rerun(self):
        await self.extension_flow('java.condition', 'java.boolean')

    async def test_textbook_focus_and_unmapped_point(self):
        ids = []
        async with self.sessions() as db:
            for code, template in [(BRANCH, 'java.condition'), (OR, 'java.boolean'), ('other', None)]:
                row = await self.b.one(db, """INSERT INTO ea.knowledge_point(org_id,course_id,code,label,definition)
                    VALUES(1,10,:code,'教材知识点',CAST(:meta AS jsonb)) RETURNING id""",
                    code=code, meta=json.dumps({'practice_template_code': template} if template else {}))
                ids.append(str(row['id']))
            await db.commit()
        branch, logic, other = ids
        draft, _, _ = await self.make_draft(dict(knowledge_point_ids=[logic], foundation_practice=True))
        q = draft['content']['questions'][1]
        self.assertEqual((q['knowledge_point_ids'], q['error_tags']), ([logic], ['concept_misconception']))
        draft, _, _ = await self.make_draft(dict(knowledge_point_ids=[branch], practice_focus='boundary_omission'))
        q, = draft['content']['questions']
        self.assertEqual((q['knowledge_point_ids'], q['error_tags']), ([branch], ['boundary_omission']))
        for pair in ([branch, other], [branch, self.point]):
            await self.make_draft(dict(extension_practice=True, knowledge_point_ids=pair), status=422)
        await self.make_draft(dict(knowledge_point_ids=[other], foundation_practice=True), status=422)

    async def test_textbook_extension(self):
        import saved_assessment
        # 仅适配上游旧初测题稿；画像、选题、补题和提交使用实际业务流程。
        async with self.sessions() as db:
            point = await self.b.one(db, """INSERT INTO ea.knowledge_point(org_id,course_id,code,label,definition)
                VALUES(1,10,:code,'分支临界值',CAST(:meta AS jsonb)) RETURNING id""",
                code=BRANCH, meta=json.dumps(dict(practice_template_code='java.condition')))
            self.point = str(point['id'])
            self.common['knowledge_point_ids'] = [self.point]
            await db.commit()
        saved = saved_assessment.build_saved

        def initial(plan, targets, *args):
            return saved(plan, {'java.condition': targets[BRANCH]}, *args)

        with patch.object(saved_assessment, 'build_saved', initial):
            await self.extension_flow(BRANCH, OR)

    async def extension_flow(self, concept, partner):
        self.initial = await self.prepare(False)
        student = self.students[4]
        first = await self.submit(4, self.initial)
        grade = await self.grade(4, first, initial=True)
        view, _, _ = await self.recommend(4, 1, concept)
        self.assertEqual(view['state'], 'deferred')
        self.assertNotIn('bank_gap', view)
        recommendations = '/courses/10/students/4/recommendations'
        rematch = recommendations + '/' + view['id'] + '/rematch'
        await self.request(student, rematch, {}, expected=403)
        gap = (await self.request(self.teacher, recommendations))['bank_gap']
        detail, = gap['details']
        self.assertEqual(detail['knowledge_point_id'], self.point)
        self.assertEqual((detail['strategy'], detail['question_types'], detail['difficulty']),
                         ('extension', ['code_text'], 'hard'))
        self.assertNotIn('evidence_id', json.dumps(gap))
        # Both changes refresh the profile, but neither changes the learner's effective performance.
        await self.grade(4, first, initial=True, previous=grade)
        self.assertEqual((await self.request(self.teacher, recommendations))['bank_gap'], gap)
        report = await self.request(student, '/courses/10/self-reports',
            dict(emotion_state='calm', learning_goal='master_concept', submission_id=first))
        self.assertEqual((await self.request(self.teacher, recommendations))['bank_gap'], gap)
        async with self.sessions() as db:
            point = await self.b.one(db, """INSERT INTO ea.knowledge_point(org_id,course_id,code,label,definition)
                VALUES(1,10,:code,'布尔表达式',CAST(:meta AS jsonb)) RETURNING id""",
                code=partner, meta=json.dumps({'practice_template_code':'java.boolean'} if partner == OR else {}))
            await db.commit()
        ids = [self.point, str(point['id'])]
        course = await self.request(self.teacher, '/courses/10')
        roles = {k['id']: k['practice_template_code'] for k in course['knowledge_points']}
        self.assertEqual([roles[k] for k in ids], ['java.condition', 'java.boolean'])
        self.assertEqual(detail['concept_id'], concept)
        no_call = self.enterContext(patch('profiling.api_client.send_chat', side_effect=AssertionError('重匹配不应调用模型')))
        draft, path, check = await self.make_draft(dict(extension_practice=True, knowledge_point_ids=ids))
        version = draft['version']
        q, = draft['content']['questions']
        self.assertEqual((q['type'], q['difficulty'], q['knowledge_point_ids']), ('code_text', 'challenge', ids))
        publication = dict(action='publish', usergroup_id=11, expected_event_no=0, previous_event_id=None,
                           validation_id=check['id'], review_id=None, policy_version_id=self.policy, reason='离线验收')
        publish = path + '/publication-events'
        await self.request(self.teacher, publish, publication, version['etag'], 409)
        updates = [(await self.request(self.teacher, rematch, {}))['updated']]
        self.assertFalse(updates[-1])
        self.assertFalse((await self.request(student, recommendations))['items'])
        review = await self.request(self.teacher, path + '/checks', dict(
            check_kind='human_review', policy_version_id=self.policy, validation_id=check['id'],
            verdict='approve', reason='核对双知识点练习'), version['etag'])
        publication['review_id'] = review['id']
        published = await self.request(self.teacher, publish, publication, version['etag'])
        updates.append((await self.request(self.teacher, rematch, {}))['updated'])
        self.assertFalse(updates[-1])
        self.assertFalse((await self.request(student, recommendations))['items'])
        now = datetime.now(timezone.utc)
        criterion = dict(criterion_id='q1', item_id='q1', description=q['rubric'],
                         maximum_score=10, knowledge_point_ids=ids)
        binding = await self.request(self.teacher, '/courses/10/bindings', dict(
            assignment_id=22, title='进阶综合练习', description='合成数据',
            resource_version_id=version['id'], rubric_version_id=None,
            new_rubric=dict(criteria=[criterion], maximum_score=10), policy_version_id=self.policy,
            publication_event_id=published['id'], usergroup_id=11, max_attempts=1,
            opens_at=(now - timedelta(minutes=1)).isoformat(), due_at=(now + timedelta(days=1)).isoformat(),
            answer_release='after_effective', allow_review=False), self.tag)
        updates.append((await self.request(self.teacher, rematch, {}))['updated'])
        self.assertTrue(updates[-1])
        await self.request(self.teacher, rematch, {}, expected=409)
        self.assertNotIn('bank_gap', await self.request(self.teacher, recommendations))
        current = await self.request(student, recommendations)
        self.assertEqual(current['profile_version_id'], report['profile_version_id'])
        self.assertEqual(current['state'], 'ready')
        item, = current['items']
        self.assertEqual(item['practice']['strategy'], 'extension')
        self.assertEqual(item['binding_id'], binding['id'])
        self.assertNotIn('evidence_id', json.dumps(current))
        answer, = draft['restricted_content']['answers']
        sid = await self.submit(4, (binding['id'], {'q1': answer['value']}), current, personal=True)
        submission = '/submissions/' + sid
        self.assertTrue((await self.request(student, submission))['personal_practice'])
        self.assertFalse((await self.request(student, '/bindings/' + binding['id']))['own_submission_ids'])
        # A second copy of the fixed template must not become a new suggestion.
        from recommendation.question_matching import match_questions, question_key
        from src.education.recommendation_candidates import _completed
        duplicate, _, _ = await self.make_draft(dict(extension_practice=True, knowledge_point_ids=ids))
        copied, = duplicate['content']['questions']
        async with self.sessions() as db:
            completed = await _completed(db, student, 10)
            jobs = await self.b.rows(db, "SELECT id FROM ea.task_run WHERE operation='recommend'")
            self.assertEqual(len(jobs), 1)
        self.assertIn(question_key(copied), completed)
        need = dict(strategy='extension', concept_id=concept, knowledge_point_id=self.point,
                    v2=True, preferred_types=['code_text'], preferred_difficulty='hard')
        candidate = dict(binding_id=binding['id'], binding_version=1, recipient_id=item['recipient_id'],
                         resource_version_id=duplicate['version']['id'], publication_event_id=published['id'],
                         questions=[copied], knowledge_point_ids={concept: self.point})
        no_call.assert_not_called()
        self.assertEqual(len(match_questions(need, [candidate], set())), 1)
        self.assertFalse(match_questions(need, [candidate], completed))
        tag = self.b.etag(0)
        review = await self.request(self.teacher, submission + '/evaluations', dict(
            source='teacher', maximum_score=10, score=10, feedback='全部正确', reason='按量规复核',
            item_scores=[dict(item_id='q1', score=10, feedback='正确')], based_on_ai_evaluation_id=None), tag)
        await self.request(self.teacher, submission + '/grade-revisions', dict(
            evaluation_id=review['id'], expected_version=0, supersedes_id=None, reason='教师确认'), tag)
        state = await self.request(student, '/courses/10/students/4/learning-state')
        result, = state['practice_outcomes']
        self.assertEqual(result['status'], 'no_baseline')
        self.assertNotIn('evidence_id', json.dumps(result))

        if os.getenv('EA_QA_ROUNDS_SUMMARY') == '1':
            print('丙', concept, view['state'], '草稿/发布/布置', updates, current['state'],
                  '推荐任务数', len(jobs), '重匹配模型调用', no_call.call_count, result['status'])
