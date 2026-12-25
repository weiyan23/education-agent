"""研究二 V2 交接。只消费有当前证据支撑的结构化字段。"""

CATEGORIES = {
    'branch_logic_error': 'knowledge_misunderstanding',
    'concept_misconception': 'knowledge_misunderstanding',
    'incomplete_key_point': 'knowledge_misunderstanding',
    'boundary_omission': 'careless_mistake',
    'misread_prompt': 'careless_mistake',
    'output_format_error': 'format_or_syntax',
    'syntax_error': 'format_or_syntax',
    'insufficient_evidence': 'insufficient_evidence',
}
LABELS = dict(branch_logic_error='分支逻辑', concept_misconception='概念辨析',
              incomplete_key_point='答题要点', boundary_omission='边界条件',
              misread_prompt='审题', output_format_error='输出格式', syntax_error='语法规范')


def difficulty(value):
    return {'基础':'basic', 'foundation':'basic', 'basic':'basic',
            '中等':'medium', 'standard':'medium', 'medium':'medium',
            '困难':'hard', 'challenge':'hard', 'hard':'hard'}.get(value, 'unspecified')


def subtype(tag):
    return 'boundary_omission' if tag == 'boundary_condition' else tag


def _first_mixed_success(mastery, short, long, refs):
    """Offer a transfer task after an all-correct mixed assessment without inferring stable mastery."""
    latest = set(short.get('evidence_ids') or ())
    if (long.get('overall_trend') != 'first_round' or len(short.get('recent_submission_ids', [])) != 1
            or not latest.intersection(refs) or not short.get('latest_max_score')
            or short.get('latest_score') != short['latest_max_score'] or short.get('recent_error_subtypes')):
        return False
    types = set()
    for point in mastery.values():
        if not latest.intersection(point.get('evidence_ids', [])):
            continue
        counts = point.get('counts') or {}
        if not counts.get('Good') or counts.get('Bad') or counts.get('Unknown'):
            return False
        types.update(t for t, c in point.get('by_question_type', {}).items() if c.get('Good'))
    return {'single_choice', 'boolean', 'short_answer', 'code_text'} <= types


def apply_profile(plan, profile, cited):
    fields = profile.get('research_fields') or {}
    envelope = fields.get('profile_dimensions') or {}
    # Persisted research fields wrap their payload. Early fixtures used the payload directly.
    dims = envelope.get('items', envelope)
    if not isinstance(dims, dict):
        raise ValueError('画像维度结构无效')
    issues = fields.get('exposed_issues') or []
    if isinstance(issues, dict):
        issues = issues.get('items', [])
    if not dims and not any('error_subtype' in i for i in issues):
        return plan
    if str(profile['id']) != plan['profile_version_id'] or str(profile['student_id']) != plan['student_id']:
        raise ValueError('画像版本或学生不匹配')
    mapping = {str(e['evidence_id']):e.get('record_id', str(e['evidence_id']))
               for e in profile['evidence_manifest']}
    mastery = dims.get('knowledge_mastery', {}).get('concepts', {})
    short = dims.get('short_term_state', {})
    long = dims.get('long_term_performance', {})
    for need in plan['needs']:
        code = need['concept_id']
        point = mastery.get(code, {})
        tier = point.get('mastery_tier')
        # Explicit null means pending. Only old snapshots that omit the field may
        # recover a unique target from their own cited, item-level observations.
        kp = point.get('knowledge_point_id')
        if not isinstance(kp, str) or not kp.strip() or kp != kp.strip():
            kp = None
        basic = point.get('by_difficulty', {}).get('basic', {})
        kinds = point.get('by_question_type', {})
        refs = [eid for eid in point.get('evidence_ids', []) if eid in mapping and mapping[eid] in cited]
        rows = []
        for issue in issues:
            if issue.get('concept_code') != code or issue.get('status') not in ('Bad','bad'):
                continue
            eid = issue.get('evidence_id')
            tag = subtype(issue.get('error_subtype') or issue.get('error_type'))
            if eid not in mapping or mapping[eid] not in cited or (kp and issue.get('knowledge_point_id') != kp):
                continue
            if tag not in CATEGORIES or issue.get('error_category', CATEGORIES[tag]) != CATEGORIES[tag]:
                continue
            if not issue.get('item_id') or not issue.get('question_type'):
                continue
            rows.append(dict(evidence_id=mapping[eid], event_id=eid, item_id=issue['item_id'],
                             question_type=issue['question_type'], error_type=tag,
                             knowledge_point_id=issue.get('knowledge_point_id'),
                             grade_id=(issue.get('effective_grade') or {}).get('grade_revision_id'),
                             submission_id=issue.get('submission_id'), binding_id=issue.get('binding_id'),
                             level=difficulty(issue.get('source_difficulty'))))
        if 'knowledge_point_id' not in point and code in mastery:
            ids = [row['knowledge_point_id'] for row in rows]
            if ids and all(isinstance(i, str) and i.strip() and i == i.strip() == ids[0] for i in ids):
                kp = ids[0]
        if not kp:
            # No confirmed target means no recommendations and no teacher bank gap.
            refs, rows = [], []
        # The recent window can contain two rounds. Its evidence_ids refer only to
        # the most recent submission. A corrected earlier grade cannot resurrect its errors.
        latest_ids = set(short.get('evidence_ids') or ())
        latest_sub = (short.get('recent_submission_ids') or [None])[-1]
        if latest_ids:
            active = [r for r in rows if r['event_id'] in latest_ids]
        elif latest_sub:
            active = [r for r in rows if r['submission_id'] == latest_sub]
        else:
            active = rows
        weak = [r for r in active if CATEGORIES[r['error_type']] == 'knowledge_misunderstanding']
        boundary = [r for r in active if r['error_type'] == 'boundary_omission'
                    and r['question_type'] == 'code_text']
        trend = long.get('concept_trends', {}).get(code, long.get('overall_trend'))
        correct = sum(group.get('Good', 0) for group in kinds.values())
        strategy, types, level = 'diagnostic', ['boolean','single_choice','short_answer'], 'basic'
        if tier == 'weak_foundation' and weak:
            strategy, types, active = 'foundation', ['boolean','single_choice'], weak
        elif boundary and tier in ('needs_consolidation', 'weak_foundation'):
            strategy, types, level, active = 'targeted', ['code_text'], 'medium', boundary
        elif (tier == 'stable_basic' and refs and not active and not basic.get('Bad')
              and (basic.get('Good', 0) >= 2 or correct >= 2)
              and trend in ('first_round', 'stable_good', 'improving', None)):
            strategy, types, level, active = 'extension', ['code_text'], None, []
        elif not active and correct and _first_mixed_success(mastery, short, long, refs):
            strategy, types, level, active = 'extension', ['code_text'], None, []
        elif active and all(CATEGORIES[r['error_type']] == 'format_or_syntax' for r in active):
            types, level = ['code_text'], None
        events = list(dict.fromkeys(r['event_id'] for r in active)) or refs
        need.update(v2=True, strategy=strategy if events else 'insufficient_evidence',
                    preferred_types=types, preferred_difficulty=level,
                    evidence_ids=list(dict.fromkeys(mapping[e] for e in events)),
                    event_ids=events, recent_errors=active, knowledge_point_id=kp,
                    mastery_tier=tier, trend=trend)
    return plan
