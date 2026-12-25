"""新教材推荐基线。使用真实匹配、编排及临时 PostgreSQL 题库查询。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import test_recommendation_handoff as qa
from task3_textbook_fixtures import BANK, BOOKS, BRANCH, OR, POINTS, STUDENTS, inputs, logic, uid
from recommendation.practice_sequence import build_practice_sequence
from recommendation.profile_handoff import apply_profile
from recommendation.question_matching import match_questions, question_key


def prepare(student):
    plan, profile, cited = inputs(student)
    return apply_profile(plan, profile, cited)


def select(student, questions, completed=()):
    plan = prepare(student)
    need = plan['needs'][0]
    resource = dict(binding_id='b', binding_version=1, recipient_id='r', resource_version_id='v',
                    publication_event_id='p', knowledge_point_ids=POINTS, questions=questions)
    candidates = match_questions(need, [resource], {question_key(q) for q in completed}, include_support=True)
    return build_practice_sequence(plan, {need['concept_id']: candidates})


def primary(result):
    return [item['item_id'] for item in result['items'] if item['primary']]


class TextbookTests(unittest.TestCase):
    def test_same_score_different_diagnoses(self):
        self.assertEqual([sum(row[1]) for row in STUDENTS.values()], [16, 16, 20])
        for questions in ([BANK['entry'], BANK['fee']], [BANK['fee'], BANK['entry']]):
            self.assertEqual(primary(select(2, questions)), ['entry'])
            self.assertEqual(primary(select(3, questions)), ['fee'])
            self.assertEqual(select(4, questions)['state'], 'deferred')

    def test_confirmed_names_and_unconfirmed_point(self):
        for book, (_, point) in BOOKS.items():
            with self.subTest(book=book):
                q = logic('other', BANK['entry']['prompt'], book)
                self.assertEqual(primary(select(2, [q])), ['other'] if point else [])
        wrong = dict(BANK['entry'], knowledge_point_ids=[uid('different')])
        self.assertFalse(select(2, [wrong])['items'])

    def test_identity_does_not_determine_strategy(self):
        for student, other in [(2, 3), (3, 2)]:
            plan, profile, cited = inputs(student)
            plan['student_id'] = str(other)
            profile['student_id'] = other
            self.assertEqual(apply_profile(plan, profile, cited)['needs'], prepare(student)['needs'])

    def test_wrong_error_only_is_a_gap(self):
        for q in [BANK['conflict'], dict(BANK['entry'], error_tags=[])]:
            result = select(2, [q])
            self.assertEqual(result['state'], 'no_content')
            self.assertEqual(result['items'], [])

    def test_matching_error_wins_in_both_orders(self):
        for keys in [('conflict', 'entry'), ('entry', 'conflict')]:
            result = select(2, [BANK[k] for k in keys])
            self.assertEqual([q['item_id'] for q in result['items']], ['entry'])
            self.assertTrue(result['items'][0]['match_relations']['same_error_type'])

    def test_eligible_ties_do_not_depend_on_query_order(self):
        first, second = BANK['entry'], logic('other', '备份成功或管理员许可时可以更新。仅备份成功，能更新吗？')
        forward = select(2, [first, BANK['conflict'], second])
        reverse = select(2, [second, BANK['conflict'], first])
        self.assertEqual(len(forward['items']), 2)
        self.assertEqual(len(primary(forward)), 1)
        self.assertEqual(forward, reverse)

    def test_scene_copy_is_not_new_practice(self):
        self.assertFalse(select(2, [BANK['copy']], [BANK['done']])['items'])
        self.assertEqual(len(select(2, [BANK['copy'], BANK['done']])['items']), 1)
        self.assertEqual(primary(select(2, [BANK['copy'], BANK['entry']], [BANK['done']])), ['entry'])

    def test_renaming_keeps_person_identity(self):
        prompt = '凭票或证件入场。小明只有票，小明能否入场？'
        key = question_key(dict(prompt=prompt))
        self.assertEqual(key, question_key(dict(prompt=prompt.replace('小明', '小林'))))
        self.assertNotEqual(key, question_key(dict(prompt=prompt.replace('小明', '小林', 1))))

    def test_error_swap_changes_selected_question(self):
        # 固定学生和知识点，只更改已确认的错误类型。
        alternate = logic('branch', '仅满足第二个条件时，是否会执行其他分支？', tag='branch_logic_error')
        for q in (BANK['entry'], alternate):
            plan, profile, cited = inputs(2)
            profile['research_fields']['exposed_issues']['items'][0]['error_subtype'] = q['error_tags'][0]
            need = apply_profile(plan, profile, cited)['needs'][0]
            resource = dict(binding_id='b', binding_version=1, recipient_id='r', resource_version_id='v',
                            publication_event_id='p', knowledge_point_ids=POINTS, questions=[BANK['entry'], alternate])
            result = build_practice_sequence(plan, {OR: match_questions(need, [resource], set())})
            self.assertEqual(primary(result), [q['item_id']])

    def test_logic_and_negation_are_preserved(self):
        old = BANK['done']
        for token in ['未满10人或', '满10人且', '超过10人或']:
            changed = dict(old, prompt=old['prompt'].replace('满10人或', token))
            self.assertNotEqual(question_key(old), question_key(changed))

    def test_unconfirmed_error_does_not_identify_misconception(self):
        plan, profile, cited = inputs(2)
        profile['research_fields']['exposed_issues']['items'] = []
        need = apply_profile(plan, profile, cited)['needs'][0]
        self.assertEqual(need['strategy'], 'diagnostic')
        self.assertEqual(need['recent_errors'], [])

    def test_boundary_requires_matching_error(self):
        wrong = dict(BANK['fee'], error_tags=['output_format_error'])
        self.assertEqual(select(3, [wrong])['state'], 'no_content')

    def test_missing_or_ambiguous_point_is_not_a_bank_gap(self):
        for conflicting in (False, True):
            plan, profile, cited = inputs(2)
            fields = profile['research_fields']
            point = fields['profile_dimensions']['items']['knowledge_mastery']['concepts'][OR]
            del point['knowledge_point_id']
            issues = fields['exposed_issues']['items']
            if conflicting:
                issues.append(dict(issues[0], knowledge_point_id=uid('other')))
            else:
                del issues[0]['knowledge_point_id']
            apply_profile(plan, profile, cited)
            self.assertEqual(plan['needs'][0]['strategy'], 'insufficient_evidence')
            self.assertEqual(build_practice_sequence(plan, {})['state'], 'insufficient_evidence')

    def test_explicit_pending_point_cannot_reuse_issue_id(self):
        plan, profile, cited = inputs(2)
        dims = profile['research_fields']['profile_dimensions']['items']
        dims['knowledge_mastery']['concepts'][OR]['knowledge_point_id'] = None
        need = apply_profile(plan, profile, cited)['needs'][0]
        self.assertEqual(need['strategy'], 'insufficient_evidence')
        self.assertFalse(need['event_ids'])

    def test_legacy_profile_can_use_unique_cited_point(self):
        plan, profile, cited = inputs(2)
        dims = profile['research_fields']['profile_dimensions']['items']
        del dims['knowledge_mastery']['concepts'][OR]['knowledge_point_id']
        apply_profile(plan, profile, cited)
        self.assertEqual(plan['needs'][0]['knowledge_point_id'], POINTS[OR])

    def test_replacing_all_ids_and_codes_preserves_match(self):
        plan, profile, cited = inputs(2)
        code, new_id = 'textbook.unit7.logic', uid('new-edition')
        plan['needs'][0]['concept_id'] = code
        fields = profile['research_fields']
        concepts = fields['profile_dimensions']['items']['knowledge_mastery']['concepts']
        concepts[code] = dict(concepts.pop(OR), knowledge_point_id=new_id)
        fields['exposed_issues']['items'][0].update(concept_code=code, knowledge_point_id=new_id)
        need = apply_profile(plan, profile, cited)['needs'][0]
        bank = dict(binding_id='b', binding_version=1, recipient_id='r', resource_version_id='v',
                    publication_event_id='p', knowledge_point_ids={code: new_id},
                    questions=[BANK['entry'], dict(BANK['entry'], item_id='new', knowledge_point_ids=[new_id])])
        self.assertEqual([q['item_id'] for q in match_questions(need, [bank], set())], ['new'])

    def test_invalid_point_lists_do_not_count_as_composite(self):
        for ids in ([POINTS[BRANCH], None], [POINTS[BRANCH], ''], POINTS[BRANCH], [POINTS[BRANCH]] * 2):
            self.assertFalse(select(4, [dict(BANK['robot'], knowledge_point_ids=ids)])['items'])

    def test_completed_and_number_only_copy(self):
        old = BANK['done']
        copy = dict(old, item_id='other', prompt=old['prompt'].replace('10', '20'))
        self.assertFalse(select(2, [old, copy], [old])['items'])

    def test_new_boundary_task_after_submission(self):
        self.assertEqual(primary(select(3, [BANK['fee'], BANK['transfer']], [BANK['fee']])), ['transfer'])


def insert_bank(pg):
    # 复用项目种子数据的审核、发布和布置 SQL，仅替换测试题和接收人。
    seed = (Path(__file__).parent/'recommendation_import'/'seed.sql').read_text()
    start = seed.index('    INSERT INTO ea.resource(')
    end = seed.index('    INSERT INTO ea.assignment_recipient', start)
    block = seed[start:end]
    left = block.index("jsonb_build_object('knowledge_point_ids'")
    right = block.index(') RETURNING id INTO version;', left)
    block = block[:left] + ':payload::jsonb' + block[right:]
    block = block.replace('1,10,20,1,version', '1,10,20,:number,version')
    pg.run("""
        INSERT INTO public."user" VALUES(3),(4);
        INSERT INTO public.userorganization(user_id,org_id) VALUES(3,1),(4,1);
        INSERT INTO public.usergroupuser(usergroup_id,user_id,org_id) VALUES(11,3,1),(11,4,1);
        INSERT INTO ea.principal(org_id,kind,user_id) VALUES(1,'human',3),(1,'human',4);
    """)
    for code, label in [(OR, '逻辑或'), (BRANCH, '临界值判断')]:
        pg.run(pg.bind("""INSERT INTO ea.knowledge_point(id,org_id,course_id,code,label)
            VALUES(:id,1,10,:code,:label)""", dict(id=POINTS[code], code=code, label=label)))
    for student in STUDENTS:
        pg.run(pg.bind("""WITH task AS (
            INSERT INTO ea.task_run(org_id,course_id,requested_by,operation,idempotency_key,input_hash)
            SELECT 1,10,id,'profile_update',:key,repeat('a',64) FROM ea.principal WHERE user_id=:student
            RETURNING id)
            INSERT INTO ea.profile_version(id,org_id,course_id,student_id,version,trigger_type,trigger_event_key,
                task_id,method_kind,capability_status,method_version,provenance,input_hash)
            SELECT :version,1,10,:student,1,'rebuild',:key,id,'research_prototype','unvalidated','qa','demo',
                repeat('b',64) FROM task""", dict(student=student, key=f'p{student}', version=prepare(student)['profile_version_id'])))

    def add(key, number, stage='assigned', *, question=None):
        question = question or BANK[key]
        payload = dict(questions=[question], knowledge_point_ids=question['knowledge_point_ids'],
                       resource_purpose='exam' if key == 'exam' else 'practice')
        # 同一进阶题从未审核到发布再到布置，始终使用同一资源版本。
        review = block.index('INSERT INTO ea.content_check')
        assign = block.index('INSERT INTO ea.assignment_binding')
        sql = block
        if key == 'robot':
            if stage == 'draft':
                sql = block[:review]
            elif stage == 'published':
                sql = 'version := :vid; ' + block[review:assign]
            elif stage == 'assigned':
                sql = """version := :vid;
                    SELECT id INTO STRICT pub FROM ea.publication_event WHERE resource_version_id=:vid;
                    SELECT id INTO STRICT rubric FROM ea.rubric_version WHERE family_id=:family;
                    """ + block[assign:]
            else:
                raise ValueError(stage)
            sql = sql.replace('ea.resource_version(org_id', 'ea.resource_version(id,org_id')
            sql = sql.replace('VALUES(1,10,resource,1', 'VALUES(:vid,1,10,resource,1')
            sql = sql.replace('gen_random_uuid(),1,100', ':family,1,100')
        if stage == 'assigned':
            sql += """INSERT INTO ea.assignment_recipient(org_id,course_id,binding_id,student_id,usergroup_id)
                      SELECT 1,10,binding,n,11 FROM unnest(:students::integer[]) n;"""
        # 私有题只发给乙，甲即便知识点吻合也不应拿到它。
        body = pg.bind(sql, dict(payload=json.dumps(payload), number=number, vid=uid("robot"), family=uid("rubric"),
                                 students=[3] if key == 'private' else [2, 3, 4]))
        pg.run("""DO $$ DECLARE teacher uuid; policy uuid; resource uuid; version uuid; rubric uuid;
            checker uuid; reviewer uuid; pub uuid; binding uuid;
            BEGIN SELECT id INTO teacher FROM ea.principal WHERE user_id=1;
            SELECT id INTO policy FROM ea.policy_version WHERE course_id=10;
            """ + body + " END $$")
    for number, key in enumerate(('entry', 'fee', 'done', 'exam', 'private'), 2):
        add(key, number)
    pg.run("""
        INSERT INTO ea.attempt(org_id,course_id,recipient_id,binding_id,student_id,
            attempt_no,resource_version_id,rubric_version_id,start_key)
        SELECT 1,10,r.id,b.id,2,1,b.resource_version_id,b.rubric_version_id,'start'
        FROM ea.assignment_recipient r JOIN ea.assignment_binding b ON b.id=r.binding_id
        JOIN ea.resource_version v ON v.id=b.resource_version_id
        WHERE r.student_id=2 AND v.content#>>'{questions,0,item_id}'='done';
        INSERT INTO ea.submission(org_id,course_id,attempt_id,student_id,idempotency_key,
            request_hash,answer_snapshot,provenance)
        SELECT 1,10,id,2,'submit',repeat('a',64),'{"answers":[{"item_id":"done","value":true}]}','demo'
        FROM ea.attempt WHERE student_id=2;
    """)
    return add


@unittest.skipUnless(qa.DEPS, '需安装 PostgreSQL 测试依赖')
class TextbookBankTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        pg = qa.SingleUserDatabase(Path(self.enterContext(TemporaryDirectory())))
        add = insert_bank(pg)
        self.enterContext(patch.object(sys, 'path', [str(qa.API), *sys.path]))
        self.enterContext(patch.dict(sys.modules, qa.upstream_stubs()))
        from src.education import recommendation_candidates as candidates, recommendation_mapping as mapping
        self.enterContext(patch.object(mapping, 'require_course', AsyncMock()))
        self.enterContext(patch.object(mapping, 'allowed_class_ids', AsyncMock(return_value=[11])))
        for name in ('rows', 'one', 'execute'):
            self.enterContext(patch.object(mapping.b, name, getattr(pg, name)))

        self.pg, self.add, self.candidates = pg, add, candidates

    async def test_edition_and_course_scope(self):
        # 同一代码有新版，历史推荐仍应绑定旧版正式编号。
        pg = self.pg
        pg.run(pg.bind("""
            INSERT INTO public.course(id,org_id,course_uuid) VALUES(12,1,'other');
            INSERT INTO ea.knowledge_point(id,org_id,course_id,code,label,version) VALUES
                (:other,1,12,:code,'逻辑或',1),
                (:next,1,10,:code,'或运算',2);
        """, dict(other=uid('other-course'), next=uid('next-edition'), code=OR)))
        actor = SimpleNamespace(org_id=1, user_id=2, role='student')
        plan = prepare(2)
        async def lookup(point):
            plan['needs'][0]['knowledge_point_id'] = point
            result = await self.candidates.resolve_question_candidates(None, actor, 10, plan)
            return result.get(OR, [])

        for invalid in (None, uid('other-course'), uid('next-edition'), POINTS[BRANCH]):
            self.assertEqual(await lookup(invalid), [])
        # 另一课程的编号不能充当进阶题的第二个知识点。
        self.add('foreign', 8, question=dict(BANK['robot'], knowledge_point_ids=[POINTS[BRANCH], uid('other-course')]))
        third = SimpleNamespace(org_id=1, user_id=4, role='student')
        groups = await self.candidates.resolve_question_candidates(None, third, 10, prepare(4))
        self.assertEqual(build_practice_sequence(prepare(4), groups)['state'], 'deferred')
        candidates = await lookup(POINTS[OR])
        self.assertEqual([q['item_id'] for q in candidates], ['entry'])
        from src.education import recommendation_import as ri
        pin, = build_practice_sequence(plan, {OR: candidates})['items']
        pin.update(knowledge_point_ids={OR: POINTS[OR]}, reason='概念辨析')
        snap = dict(resources=[pin], course_id=10, student_id=2)
        result = await ri._read_sequence(None, actor, {'id': plan['profile_version_id']},
                                         snap, {'id': uid('rec'), 'items': []}, lock=True)
        self.assertEqual(result['items'][0]['practice']['item_id'], 'entry')

    async def test_available_missing_and_added(self):
        pg, add, candidates = self.pg, self.add, self.candidates

        async def run(student, stage):
            actor = SimpleNamespace(org_id=1, user_id=student, role='student')
            plan = prepare(student)
            groups = await candidates.resolve_question_candidates(None, actor, 10, plan, include_support=True)
            result = build_practice_sequence(plan, groups)
            ids = [q['item_id'] for group in groups.values() for q in group]
            print(STUDENTS[student][0], stage, result['state'], '候选', sorted(ids), '主练习', primary(result))
            return result, ids

        add('conflict', 8)
        add('copy', 9)
        for student, item in [(2, 'entry'), (3, 'fee')]:
            result, ids = await run(student, '有题')
            self.assertEqual(ids, [item])
            self.assertEqual(primary(result), [item])
        # 检查负例确实入库。
        self.assertEqual(pg.query("SELECT count(*) n FROM ea.submission WHERE student_id=2")[0]['n'], 1)
        self.assertEqual(pg.query("""SELECT r.student_id FROM ea.assignment_recipient r
            JOIN ea.assignment_binding b ON b.id=r.binding_id
            JOIN ea.resource_version v ON v.id=b.resource_version_id
            WHERE v.content#>>'{questions,0,item_id}'='private'"""), [{'student_id': 3}])
        for stage in ('missing', 'draft', 'published', 'assigned'):
            if stage != 'missing':
                add('robot', 7, stage)
            result, ids = await run(4, stage)
            if stage == 'assigned':
                self.assertEqual(primary(result), ['robot'])
            else:
                self.assertNotIn('robot', ids)
                self.assertEqual(result['state'], 'deferred')
                self.assertFalse(result['items'])


if __name__ == '__main__':
    unittest.main()
