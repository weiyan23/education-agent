"""V2 交接验收。三类画像使用同一题库和同一知识点。"""
import unittest

from recommendation.profile_handoff import apply_profile, difficulty
from recommendation.question_matching import match_questions
from recommendation.practice_sequence import build_practice_sequence
from test_practice_sequence import bank


def inputs(tier, error=None):
    point = dict(knowledge_point_id='kp', mastery_tier=tier, evidence_ids=['event'],
                 by_question_type={'boolean':{'Good':1}},
                 by_difficulty={'basic':dict(Good=2,Bad=int(tier=='weak_foundation'))})
    dims = dict(knowledge_mastery={'concepts':{'branch':point}},
                error_patterns={'by_category':{'knowledge_misunderstanding':1}},
                short_term_state={'recent_error_subtypes':[error]},
                long_term_performance={'overall_trend':'stable_good'})
    issues = [dict(evidence_id='event', concept_code='branch', knowledge_point_id='kp',
                   item_id='q4', question_type='code_text', source_difficulty='基础' if tier=='weak_foundation' else '中等',
                   error_subtype=error,status='Bad')] if error else []
    profile = dict(id='version',student_id=1,evidence_manifest=[dict(evidence_id='event',record_id='record')],
                   research_fields=dict(profile_dimensions=dims,exposed_issues={'items':issues}))
    plan = dict(schema='practice-needs-v1',student_id='1',profile_version_id='version',
                decision='recommend',needs=[dict(concept_id='branch')])
    return plan, profile


def select(plan,profile,resources=None):
    apply_profile(plan,profile,['record'])
    candidates = match_questions(plan['needs'][0],resources or [bank()],set(),include_support=True)
    return build_practice_sequence(plan,{'branch':candidates})


class HandoffTests(unittest.TestCase):
    def test_first_mixed_transfer_never_marks_stable_mastery(self):
        plan, profile = inputs('insufficient_data')
        dims = profile['research_fields']['profile_dimensions']
        dims['long_term_performance']['overall_trend'] = 'first_round'
        short = dims['short_term_state']
        short.update(recent_submission_ids=['first'], evidence_ids=['event'],
                     latest_score=20, latest_max_score=20, recent_error_subtypes=[])
        point = dims['knowledge_mastery']['concepts']['branch']
        point['counts'] = dict(Good=1, Bad=0, Unknown=0)
        def strategy():
            return apply_profile(plan, profile, ['record'])['needs'][0]['strategy']
        self.assertEqual(strategy(), 'diagnostic')
        for kind in ('single_choice', 'short_answer', 'code_text'):
            dims['knowledge_mastery']['concepts'][kind] = dict(
                evidence_ids=['event'], by_question_type={kind: {'Good': 1}},
                counts=dict(Good=1, Bad=0, Unknown=0))
        self.assertEqual(strategy(), 'extension')
        self.assertEqual(plan['needs'][0]['mastery_tier'], 'insufficient_data')
        short['latest_score'] = 19
        self.assertEqual(strategy(), 'diagnostic')
        short['latest_score'] = 20
        point['counts']['Unknown'] = 1
        self.assertEqual(strategy(), 'diagnostic')
        point['counts']['Unknown'] = 0
        short['evidence_ids'] = ['unrelated']
        self.assertEqual(strategy(), 'diagnostic')

    def test_latest_submission_wins_over_regraded_old_error(self):
        plan, profile = inputs('stable_basic', 'boundary_omission')
        fields = profile['research_fields']
        dims = fields['profile_dimensions']
        fields['profile_dimensions'] = {'items': dims}
        profile['evidence_manifest'].append(dict(evidence_id='latest', record_id='new-record'))
        dims['short_term_state']['evidence_ids'] = ['latest']
        dims['knowledge_mastery']['concepts']['branch']['evidence_ids'].append('latest')
        apply_profile(plan, profile, {'record', 'new-record'})
        self.assertEqual(plan['needs'][0]['strategy'], 'extension')
        self.assertEqual(plan['needs'][0]['recent_errors'], [])

    def test_foundation(self):
        resource = bank()
        for q in resource['questions']:
            if q['type'] in ('boolean', 'single_choice'):
                q['error_tags'] = ['concept_misconception']
        result = select(*inputs('weak_foundation','concept_misconception'), [resource])
        self.assertEqual([i['type'] for i in result['items']],['boolean','single_choice'])
        self.assertTrue(all(i['difficulty']=='basic' for i in result['items']))

    def test_foundation_cannot_use_unrelated_or_untagged_bank(self):
        # The original shared bank has a boundary question and an untagged choice.
        result = select(*inputs('weak_foundation', 'concept_misconception'))
        self.assertEqual((result['state'], result['items']), ('no_content', []))

    def test_legacy_point_must_be_recoverable_from_cited_records_only(self):
        plan, profile = inputs('needs_consolidation', 'boundary_omission')
        fields = profile['research_fields']
        point = fields['profile_dimensions']['knowledge_mastery']['concepts']['branch']
        del point['knowledge_point_id']
        issues = fields['exposed_issues']['items']
        issues.append(dict(issues[0], evidence_id='other', knowledge_point_id='kp2'))
        profile['evidence_manifest'].append(dict(evidence_id='other', record_id='other-record'))
        need = apply_profile(plan, profile, ['record'])['needs'][0]
        self.assertEqual(need['knowledge_point_id'], 'kp')
        apply_profile(plan, profile, ['record', 'other-record'])
        self.assertEqual((need['strategy'], need['knowledge_point_id']), ('insufficient_evidence', None))
        self.assertFalse(need['recent_errors'])
        self.assertFalse(need['event_ids'])

    def test_equally_relevant_questions_keep_number_order(self):
        resource = bank()
        first = dict(resource['questions'][-1], item_id='q1', prompt='有卡或有预约即可入馆。',
                     error_tags=['concept_misconception'])
        second = dict(first, item_id='q2', prompt='收到短信或邮件时是否提醒？')
        for order in ([first, second], [second, first]):
            resource['questions'] = order
            result = select(*inputs('weak_foundation', 'concept_misconception'), [resource])
            self.assertEqual([q['item_id'] for q in result['items']], ['q1', 'q2'])

    def test_boundary(self):
        plan, profile = inputs('needs_consolidation','boundary_omission')
        items = select(plan,profile)['items']
        self.assertEqual([i['type'] for i in items],['boolean','single_choice','code_text'])
        self.assertFalse(items[0]['match_relations']['same_question_type'])
        self.assertTrue(all(items[-1]['match_relations'].values()))
        self.assertEqual(items[-1]['source_items'][0]['evidence_id'],'event')
        self.assertEqual(items[-1]['source_items'][0]['item_id'],'q4')

    def test_extension(self):
        for level in ('中等','hard'):
            resource = bank()
            next(q for q in resource['questions'] if q['item_id']=='advanced')['difficulty']=level
            result = select(*inputs('stable_basic'),[resource])
            self.assertEqual([i['item_id'] for i in result['items']],['advanced'])

    def test_deferred_and_exam(self):
        result = select(*inputs('stable_basic'),[dict(bank(),resource_purpose='exam')])
        self.assertEqual(result['state'],'deferred')
        self.assertEqual(result['items'],[])

    def test_format_only(self):
        resource = bank()
        resource['questions'][0]['error_tags'] = ['output_format_error']
        items = select(*inputs('needs_consolidation','output_format_error'),[resource])['items']
        self.assertEqual([i['item_id'] for i in items],['other'])
        self.assertEqual(items[0]['strategy'],'diagnostic')

    def test_unbound_and_wrong_version(self):
        plan,profile = inputs('needs_consolidation','boundary_omission')
        profile['evidence_manifest'] = []
        self.assertEqual(select(plan,profile)['state'],'insufficient_evidence')
        profile['id']='different'
        with self.assertRaises(ValueError):
            select(plan,profile)

    def test_missing_level(self):
        self.assertEqual(difficulty(None),'unspecified')
