"""第三周合成输入。正式联调时用课程目录、有效画像和已布置资源替换。"""
from uuid import NAMESPACE_URL, uuid5


def uid(key):
    return str(uuid5(NAMESPACE_URL, 'task3/week3/' + key))


OR, BRANCH = 'chapter5.disjunction', 'chapter5.threshold'
POINTS = {OR: uid(OR), BRANCH: uid(BRANCH)}
# 上游已确认的映射，待核对项没有正式编号。
BOOKS = {'教材甲': ('逻辑或', POINTS[OR]), '教材乙': ('或运算', POINTS[OR]),
         '待确认': ('或运算', None)}
STUDENTS = {
    2: ('甲', [2, 0, 4, 10], OR, 'weak_foundation', 'concept_misconception', '误以为两个条件必须同时成立'),
    3: ('乙', [2, 4, 4, 6], BRANCH, 'needs_consolidation', 'boundary_omission', '温度等于 −20 ℃ 时漏掉等号'),
    4: ('丙', [2, 4, 4, 10], BRANCH, 'stable_basic', None, '基础题全部正确'),
}


def inputs(student):
    name, scores, code, tier, tag, feedback = STUDENTS[student]
    event, record = uid(name + '/event'), uid(name + '/record')
    point = dict(knowledge_point_id=POINTS[code], mastery_tier=tier, evidence_ids=[event],
                 by_difficulty={'basic': dict(Good=2 if not tag else 0, Bad=int(code == OR and bool(tag)))})
    issues = []
    if tag:
        issues.append(dict(evidence_id=event, concept_code=code, knowledge_point_id=POINTS[code],
                           item_id='q2' if code == OR else 'q4', status='Bad', error_subtype=tag,
                           question_type='boolean' if code == OR else 'code_text',
                           source_difficulty='basic' if code == OR else 'medium',
                           submission_id=uid(name + '/submission'),
                           effective_grade={'grade_revision_id': uid(name + '/grade')}))
    dims = dict(knowledge_mastery={'concepts': {code: point}},
                short_term_state={'evidence_ids': [event]}, long_term_performance={'overall_trend': 'first_round'})
    profile = dict(id=uid(name + '/profile'), student_id=student,
                   evidence_manifest=[dict(evidence_id=event, record_id=record)],
                   research_fields=dict(profile_dimensions={'items': dims}, exposed_issues={'items': issues}))
    # 模拟外部目标与引用，不指定选题策略、题号或排序。
    plan = dict(schema='practice-needs-v1', student_id=str(student), profile_version_id=profile['id'],
                decision='recommend', needs=[dict(concept_id=code)])
    return plan, profile, [record]


def logic(item, prompt, book='教材乙', tag='concept_misconception'):
    _, point = BOOKS[book]
    return dict(item_id=item, prompt=prompt, type='boolean', difficulty='basic', maximum_score=4,
                knowledge_point_ids=[point] if point else [], error_tags=[tag])


def coding(item, prompt, advanced=False):
    return dict(item_id=item, prompt=prompt, type='code_text', maximum_score=10,
                difficulty='hard' if advanced else 'medium',
                knowledge_point_ids=list(POINTS.values()) if advanced else [POINTS[BRANCH]],
                error_tags=[] if advanced else ['boundary_omission'])


BANK = {
    'entry': logic('entry', '凭预约码或学生证可入馆。小林只有学生证，能否入馆？'),
    'fee': coding('fee', '编写运费函数。重量不超过5千克收费10元，否则收费18元，验证恰好5千克。'),
    'done': logic('done', '公交车满10人或下雨时发车。满员但未下雨，是否发车？', '教材甲'),
    'exam': logic('exam', '有通行证或收到邀请可入场。仅有邀请能否入场？'),
    'private': logic('private', '温度过高或烟雾超标报警。仅烟雾超标会报警吗？'),
    'conflict': logic('conflict', '输出 true 时首字母是否需要大写？', tag='output_format_error'),
    'copy': logic('copy', '校车满10人或下雨时发车。满员但未下雨，是否发车？'),
    'robot': coding('robot', '编写机器人调度函数。电量低于15或低于40且无紧急任务时充电，桩忙则排队。', True),
    'transfer': coding('transfer', '编写停车计费程序。首60分钟免费，之后每满或不足30分钟计费一次，验证60和61分钟。'),
}
