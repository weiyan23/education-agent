'''HTTP-level check of a personal follow-up, regrading, and evidence visibility.'''
import json
import unittest

import test_recommendation_extension_gap as gap
import test_three_student_rounds as rounds


@unittest.skipUnless(rounds.loop.qa.DEPS, '需要临时 PostgreSQL 和 V2 API 测试依赖')
class PracticeOutcomeFlow(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = rounds.ThreeStudentRounds.asyncSetUp
    request = rounds.ThreeStudentRounds.request
    prepare = rounds.ThreeStudentRounds.prepare
    submit = rounds.ThreeStudentRounds.submit
    grade = rounds.ThreeStudentRounds.grade
    recommend = rounds.ThreeStudentRounds.recommend

    async def add_focus(self, assignment, focus):
        async with self.sessions() as db:
            await self.b.execute(db, """INSERT INTO public.assignment(id,course_id,org_id,title)
                VALUES(:id,10,1,'专项复测')""", id=assignment)
            await db.commit()
        draft, path, check = await gap.ExtensionGapTests.make_draft(self, dict(practice_focus=focus))
        binding, _ = await rounds.publish_sheet(self, draft, path, check, assignment, '专项复测')
        return binding

    async def test_repeated_problem_and_teacher_correction(self):
        self.initial = await self.prepare(False)
        binding, answers = await self.prepare(True)
        student = self.students[3]
        first = await self.submit(3, self.initial)
        await self.grade(3, first, initial=True)
        view, _, _ = await self.recommend(3, 1)
        main, = [row for row in view['items'] if row['practice']['primary']]
        self.assertEqual(main['practice']['item_id'], 'q4')
        opened = await self.request(student, main['open_api_path'])
        started = await self.request(student, f'/bindings/{binding}/attempts', dict(
            recommendation_id=view['id'], recommendation_rank=main['practice']['rank'],
            personal_practice=True, recommended_item_id='q4',
            recipient_id=opened['recipient']['id']), opened['etag'])
        path = '/attempts/' + started['id']
        # The submitted code really misses the equality branch. No Java execution or model call.
        code = answers['q4'].replace('weight <= 3', 'weight < 3')
        self.assertNotEqual(code, answers['q4'])
        saved = await self.request(student, path + '/draft', dict(
            draft=dict(answers=[dict(item_id='q4', value=code)]),
            expected_version=started['draft_revision']), started['etag'], method='PUT')
        receipt = await self.request(student, path + '/submissions', dict(
            answer_hash=saved['draft_hash'], expected_version=saved['draft_revision']), saved['etag'])
        endpoint = '/submissions/' + receipt['submission_id']
        state_path = '/courses/10/students/3/learning-state'
        rec = '/courses/10/students/3/recommendations'
        pending = await self.request(student, state_path)
        outcome, = pending['practice_outcomes']
        self.assertEqual(outcome['status'], 'inconclusive')
        self.assertIn('尚未评分', outcome['summary'])
        self.assertNotIn('before', outcome)
        self.assertNotIn('after', outcome)
        self.assertTrue(any(p['personal_practice'] for p in pending['pending_submissions']))
        targets = {key: await self.add_focus(i, key) for i, key in enumerate(
            ('boundary_omission', 'output_format_error'), 23)}
        previous = None
        # 前两次从答案识别漏等号，最后一次按教师反馈更换错因。
        score = 7
        for feedback, status in [('重新核对程序', 'recurring'), ('重新核对程序', 'recurring'),
                                 ('输出格式错误', 'inconclusive')]:
            revision = previous['revision'] if previous else 0
            tag = self.b.etag(revision)
            review = await self.request(self.teacher, endpoint + '/evaluations', dict(
                source='teacher', maximum_score=10, score=score, feedback=feedback, reason='人工复核',
                item_scores=[dict(item_id='q4', score=score, feedback=feedback)],
                based_on_ai_evaluation_id=None), tag)
            previous = await self.request(self.teacher, endpoint + '/grade-revisions', dict(
                evaluation_id=review['id'], expected_version=revision,
                supersedes_id=previous['id'] if previous else None, reason='复核'), tag)
            teacher = await self.request(self.teacher, state_path)
            outcome, = teacher['practice_outcomes']
            self.assertEqual(outcome['status'], status)
            self.assertEqual(outcome['before']['score'], 6)
            self.assertEqual(outcome['after']['score'], score)
            point, = teacher['learning_progress']
            self.assertEqual([r['submission_id'] for r in point['rounds']], [first])
            student_view = await self.request(student, state_path)
            student_result, = student_view['practice_outcomes']
            self.assertEqual(student_result['status'], status)
            self.assertNotIn('evidence_id', json.dumps(student_result))
            for side in ('before', 'after'):
                self.assertNotIn(side, student_result)
                source = '/evidence/' + outcome[side]['evidence_id'] + '/content'
                await self.request(student, source, expected=403)
                detail = await self.request(self.teacher, source)
                self.assertEqual(detail['submission_id'], first if side == 'before' else receipt['submission_id'])

            if revision == 0:
                current, _, _ = await self.recommend(3, 2)
            else:
                current = await self.request(student, rec)
            # 同分同错因保留原入口，改判后换题并拒绝旧入口。
            self.assertEqual(current['profile_version_id'], student_view['profile_version_id'])
            self.assertNotIn('bank_gap', await self.request(self.teacher, rec))
            chosen, = [r for r in current['items'] if r['practice']['primary']]
            focus = 'boundary_omission' if status == 'recurring' else 'output_format_error'
            self.assertEqual(chosen['binding_id'], targets[focus])
            self.assertNotIn((binding, 'q4'), [(r['binding_id'], r['practice']['item_id'])
                                               for r in current['items']])
            link = chosen['open_api_path']
            if revision == 0:
                original = link
            elif revision == 1:
                self.assertEqual(link, original)
            else:
                self.assertIn('输出格式', student_result['suggestion'])
                await self.request(student, original, expected=409)
            opened = await self.request(student, link)
            self.assertEqual(opened['id'], targets[focus])
            self.assertTrue(opened['personal_available'])
            self.assertNotIn('answer_key', opened)
