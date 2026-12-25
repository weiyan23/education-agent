"""Compare a personal follow-up with its original difficulty using current, scoped grades only."""

# Student guidance describes the learning goal, never a diagnosis or a raw reference.
_GOALS = {
    'concept_misconception': '概念辨析',
    'branch_logic_error': '分支逻辑',
    'incomplete_key_point': '答题要点',
    'boundary_omission': '临界值判断',
    'misread_prompt': '审题',
    'output_format_error': '输出格式',
    'syntax_error': '语法规范',
}


def _tag(value):
    return 'boundary_omission' if value == 'boundary_condition' else value


def _detail(observation):
    mark = observation['item_grade']
    return dict(item_id=observation['item_id'], score=mark['score'],
                maximum_score=mark['max_score'], evidence_id=observation['evidence_id'])


def _result(before, after, target, tested, teacher):
    """Do not infer a missing diagnosis from a score or a different type of mistake."""
    if not before or not after:
        return ('inconclusive', '缺少对应小题的有效评分或分析，暂时无法判断变化。',
                '请核对两道题的逐题评分及知识点。' if teacher else '可以请老师帮你核对这两次作答。')
    if before['status'] != 'Bad' or _tag(before.get('error_subtype')) != target:
        return ('not_comparable', '原题的最新评价已变化，不能再沿用原先的判断。',
                '请按最新批阅结果重新确认练习重点。' if teacher else '请按老师最新的反馈继续练习。')
    if (before['item_grade']['score'] == before['item_grade']['max_score'] or
            (after['status'] == 'Bad' and after['item_grade']['score'] == after['item_grade']['max_score']) or
            (after['status'] == 'Good' and after['item_grade']['score'] < after['item_grade']['max_score'])):
        return ('inconclusive', '当前评分和问题分析存在差异，暂时无法判断变化。',
                '请核对标记的错因和该题得分。' if teacher else '请向老师确认本题的反馈。')
    if after['status'] == 'Bad' and _tag(after.get('error_subtype')) == target:
        return ('recurring', '本次补练中再次出现了同一类问题。',
                '建议对照两次作答讲解出错步骤，再换题复测。' if teacher else '请对照老师的反馈找出出错步骤，再试一道同类题。')
    if after['status'] == 'Good' and after.get('error_subtype') in (None, 'none'):
        if not tested:
            return ('inconclusive', '这道题答对了，但还不能确认它考查了上次出错的环节。',
                    '请安排标明相同练习重点的题目复测。' if teacher else '建议再做一道针对上次问题的专项题。')
        return ('improved', '本次专项题答对了，未再出现上次的问题。',
                '暂停本轮专项补练，后续用新情境检查能否独立完成。' if teacher else '先说说这次做对的关键步骤，再尝试把它用到新情境中。')
    # 新错因只决定下一步练习，不能证明原问题已经解决。
    goal = _GOALS.get(_tag(after.get('error_subtype')))
    if after['status'] == 'Bad' and goal:
        return ('inconclusive', '这次扣分原因有变化，暂时无法判断原问题是否改善。',
                f'建议围绕{goal}安排新题。' if teacher else f'请对照本题反馈，重点检查{goal}。')
    return ('inconclusive', '这次作答还不足以判断原问题是否改善。',
            '请核对本次扣分原因，必要时安排同类题复测。' if teacher else '请查看本题反馈，确认需要再练习的步骤。')


def practice_outcomes(grades, profile, *, teacher=False):
    """Rows are newest submission first. Ignore superseded or untraceable observations.

    The assignment freezes the target and original submission, not a permanent score.
    Regrading either side replaces its assessment without creating an extra round.
    """
    observations = ((profile.get('research_fields') or {}).get('observations') or {}).get('items') or []
    evidence = {str(e['evidence_id']) for e in profile.get('evidence_manifest') or []}
    current = {str(g['submission_id']): g for g in grades}
    indexed = {}
    for row in observations:
        sid = str(row.get('submission_id'))
        grade = current.get(sid)
        if not grade or not row.get('item_id') or 'status' not in row:
            continue
        if (str(row.get('grade_revision_id')) != str(grade['id']) or
                str(row.get('evidence_id')) not in evidence):
            continue
        mark = row.get('item_grade') or {}
        score, maximum = mark.get('score'), mark.get('max_score')
        if (type(score) not in (int, float) or type(maximum) not in (int, float)
                or not 0 <= score <= maximum or maximum <= 0):
            continue
        # A total, or a model's own estimate, is never a substitute for an item score.
        marks = [i for i in grade.get('outcome_scores') or [] if i.get('item_id') == row['item_id']]
        if (len(marks) != 1 or marks[0].get('score') != score or
                marks[0].get('maximum_score', maximum) != maximum):
            continue
        key = (sid, row['item_id'], str(row.get('knowledge_point_id')), row.get('concept_code'))
        indexed[key] = row if key not in indexed else None

    results = []
    seen = set()
    for grade in grades:
        practice = grade.get('personal_practice') or {}
        kp, code = practice.get('knowledge_point_id'), practice.get('concept_id')
        if not kp or not code or not practice.get('item_id'):
            continue
        after = indexed.get((str(grade['submission_id']), practice['item_id'], kp, code))
        tags = {_tag(tag) for tag in practice.get('matched_errors') or []}
        origins = practice.get('origin_issues') or []
        if not origins:
            if (kp, None) not in seen:
                seen.add((kp, None))
                result = dict(knowledge_point_id=kp, label='进阶练习' if practice.get('strategy') == 'extension' else '补充练习',
                              status='no_baseline', summary='本次练习没有对应的原错题，暂不比较变化。',
                              suggestion='请结合本题表现安排下一次练习。' if teacher else '请查看本题反馈，继续巩固。')
                if teacher and after:
                    result['after'] = _detail(after)
                results.append(result)
            continue
        for origin in origins:
            target = _tag(origin.get('error_subtype'))
            if target not in _GOALS or (kp, target) in seen:
                continue
            if tags and target not in tags:
                continue
            sid = str(origin.get('submission_id'))
            earlier = current.get(sid)
            if not earlier or (origin.get('knowledge_point_id'), origin.get('concept_code')) != (kp, code):
                continue
            before = indexed.get((sid, origin.get('item_id'), kp, code))
            if (earlier['submitted_at'] >= grade['submitted_at'] or
                    earlier['provenance'] != grade['provenance'] or grade['provenance'] not in ('demo', 'real')):
                status, summary, suggestion = ('not_comparable', '两次作答的顺序或来源无法核对。',
                                               '请重新安排同类题复测。' if teacher else '请再做一道同类题。')
            else:
                status, summary, suggestion = _result(before, after, target, target in tags, teacher)
            seen.add((kp, target))
            result = dict(knowledge_point_id=kp, label=_GOALS[target], status=status,
                          summary=summary, suggestion=suggestion)
            if teacher:
                if before:
                    result['before'] = _detail(before)
                if after:
                    result['after'] = _detail(after)
            results.append(result)
    return results
