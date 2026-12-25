"""Offline Java practice drafts. Their source link records the teacher's selection."""

# title, task, expected Java, marking guidance, rationale
_TEMPLATES = {
    'extension': (
        '进阶练习 · 机器人充电调度',
        '实现 static int action(int power, boolean dockFree, boolean urgent)。'
        '电量不在 0 到 100 之间时返回 -1。电量低于 15，或电量不足 40 且没有紧急任务时，'
        '若充电桩空闲返回 1（充电），否则返回 2（排队）。其他情况返回 0（继续工作）。'
        '例如 action(15, true, true) 返回 0，action(14, false, true) 返回 2。'
        '另给出能检验 40 这个边界的调用及期望值，可写在注释中。',
        'static int action(int power, boolean dockFree, boolean urgent) {\n'
        '    if (power < 0 || power > 100) return -1;\n'
        '    if (power < 15 || (power < 40 && !urgent)) return dockFree ? 1 : 2;\n'
        '    return 0;\n} // action(40, true, false) 应返回 0',
        '无效电量 2 分，组合条件及边界 4 分，充电和排队分支 2 分，40 的测试用例 2 分。',
        '先排除非法输入。低电量时紧急任务不能取消充电，电量恰好为 40 时无需充电。'),
    'boundary_omission': (
        '专项练习 · 音量调节',
        '实现 static int step(int volume)。若音量不在 0 到 100 内，返回 -1。'
        '低于 30 返回 3，30 到 80（含两端）返回 2，超过 80 返回 1。'
        '例如 step(30) 和 step(80) 均返回 2，step(81) 返回 1。',
        'static int step(int volume) {\n    if (volume < 0 || volume > 100) return -1;\n'
        '    if (volume < 30) return 3;\n    if (volume <= 80) return 2;\n    return 1;\n}',
        '有效范围 2 分，30 与 80 两个临界值各 3 分，其余分段 2 分。',
        '先排除非法音量，再用小于 30 和小于等于 80 依次判断。'),
    'syntax_error': (
        '专项练习 · 修正条件判断',
        '修正以下 Java 方法中的语法与运算符错误，使其在且仅在 x 为 0 时返回 true。'
        '请提交完整方法。原方法为 static boolean zero(int x) { if (x = 0) return true else return false; }',
        'static boolean zero(int x) { return x == 0; }',
        '正确使用比较运算符 5 分，语法完整且返回布尔值 5 分。',
        '比较两个整数需要使用 ==。直接返回比较结果可以省去两个返回分支。'),
    'output_format_error': (
        '专项练习 · 统一状态标签',
        '实现 static String label(int n)。返回字符串，格式为大写状态词、英文冒号和原整数，'
        '不含空格或换行。非负数使用 PLUS，负数使用 MINUS。例如 label(0) 返回 "PLUS:0"，'
        'label(-3) 返回 "MINUS:-3"。',
        'static String label(int n) { return (n >= 0 ? "PLUS:" : "MINUS:") + n; }',
        '分支正确 4 分，大小写、冒号和数字格式各 2 分。',
        '按符号选取固定前缀，保留原数字的负号，不添加空格。'),
}


def textbook_practice(source, ids, rows, focus, selection):
    """Offline teacher drafts. Bind the chosen passages before constructing any question."""
    from src.education.security import fail
    from src.education.business_routes import assessment_modules
    assessment_modules()
    from textbook_generation import confirmed_points
    targets = {p['code']: str(p['id']) for p in rows}
    try:
        points = confirmed_points(source, targets, selection)
    except ValueError:
        fail('INVALID_KNOWLEDGE_POINTS', 422, '请核对课程知识点和本章出处')
    names = {p['name'] for p in points}
    required = {'logic_or': {'逻辑或'}, 'weight_fee': {'温度分档覆盖'},
                'robot': {'逻辑或', '分支判断顺序'}}
    if names != required[focus] or len(targets) != len(ids) or len(names) != len(ids):
        fail('INVALID_KNOWLEDGE_POINTS', 422, '所选知识点与补练模板不匹配')
    if focus == 'logic_or':
        title, prompt, answer, rubric, reason = (
            '图书馆入馆判断', '图书馆刷校园卡或出示预约码即可入馆。小林没带卡，预约码有效。'
            '判断 hasCard || validCode 的结果是否为 true。', True,
            '判断正确得 4 分。', '两个条件有一个成立，逻辑或为真。')
    elif focus == 'weight_fee':
        title, prompt, answer, rubric, reason = (
            '按重量分段计费', '实现 static int fee(int weight)。重量为正整数，不超过 3 千克收 5 元，'
            '超过 3 千克且不超过 8 千克收 9 元，其他情况收 15 元。返回费用。',
            'static int fee(int weight) { if (weight <= 3) return 5; if (weight <= 8) return 9; return 15; }',
            '基本功能 6 分，3 和 8 两个分档点各 2 分。', '两个上界都包含等号，从小到大依次判断。')
    else:
        title, prompt, answer, rubric, reason = _TEMPLATES['extension']
    order = {identity: i for i, identity in enumerate(ids)}
    points.sort(key=lambda p: order[p['knowledge_point_id']])
    locator = '；'.join(f"{p['chapter_title'][:32]} · PDF 第 {p['page']} 页第 {p['paragraph']} 段"
                       for p in points)
    question = dict(item_id='q1', type='boolean' if focus == 'logic_or' else 'code_text',
                    maximum_score=4 if focus == 'logic_or' else 10, prompt=prompt, rubric=rubric,
                    knowledge_point_ids=ids, source_locator=locator,
                    difficulty={'logic_or':'foundation', 'weight_fee':'standard', 'robot':'challenge'}[focus])
    if focus != 'logic_or':
        question['language'] = 'java'
    if focus != 'robot':
        question['error_tags'] = ['concept_misconception' if focus == 'logic_or' else 'boundary_omission']
    ref = dict(resource_version_id=str(source['id']), content_hash=source['content_hash'], locator=locator)
    return (dict(title=title, body_text='请独立完成本次练习。', questions=[question],
                 knowledge_point_ids=ids, source_refs=[ref]),
            dict(answers=[dict(item_id='q1', value=answer, rationale=reason)],
                 grading_notes='教师选用的教材迁移练习，发布前须核对题目和评分标准。'))


def template_code(point):
    # 只信任课程目录的显式模板映射，旧课程保留原代码。
    code = (point.get('definition') or {}).get('practice_template_code', point['code'])
    return code if code in ('java.condition', 'java.boolean') else None


async def _course_points(db, actor, course, ids):
    from src.education import business as b

    return await b.rows(db, """SELECT id,code,definition FROM ea.knowledge_point
        WHERE org_id=:org AND course_id=:course AND id=ANY(CAST(:ids AS uuid[]))""",
        org=actor.org_id, course=course, ids=ids)


async def template_codes(db, actor, course, ids):
    from src.education.security import fail
    points = await _course_points(db, actor, course, ids)
    codes = {template_code(p) for p in points}
    if None in codes or len(codes) != len(ids) or len({p['code'] for p in points}) != len(ids):
        fail('INVALID_KNOWLEDGE_POINTS', 422, '请核对本课程的模板对应关系和知识点版本')
    return codes


async def make_practice(db, actor, course, source, ids, focus, selection=None):
    from src.education.security import fail

    extension = focus == 'extension'
    if source['kind'] not in ('source_text', 'lesson') or source['course_id'] != course:
        fail('INVALID_SOURCE_TEXT', 422)
    if focus in ('logic_or', 'weight_fee', 'robot') and selection:
        points = await _course_points(db, actor, course, ids)
        return textbook_practice(source, ids, points, focus, selection)
    codes = await template_codes(db, actor, course, ids)
    if (focus not in _TEMPLATES
            or (extension and codes != {'java.condition', 'java.boolean'})
            or (not extension and codes != {'java.condition'})):
        fail('INVALID_KNOWLEDGE_POINTS', 422, '请选择与本题匹配的条件分支或布尔表达式知识点')
    title, prompt, solution, rubric, rationale = _TEMPLATES[focus]
    question = dict(item_id='q1', type='code_text', language='java', maximum_score=10,
                    prompt=prompt, rubric=rubric, knowledge_point_ids=ids,
                    difficulty='challenge' if extension else 'standard')
    if not extension:
        question['error_tags'] = [focus]
    material = dict(resource_version_id=str(source['id']), content_hash=source['content_hash'],
                    locator='教师关联的课程资料，题目来自固定练习模板')
    content = dict(title=title, body_text='请提交 Java 方法，由教师按评分标准批阅。',
                   questions=[question], knowledge_point_ids=ids, source_refs=[material])
    restricted = dict(answers=[dict(item_id='q1', value=solution, rationale=rationale)],
                      grading_notes='按题目量规人工批阅。参考代码未经自动执行。')
    return content, restricted
