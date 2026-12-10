"""把正式 B 的知识目标与冻结画像转换为学生可读、不过度推断的推荐文案。"""
from typing import Any, Mapping, Sequence


_STATE_TEXT = {
    'good': '已有证据显示掌握较好',
    'bad': '已有证据显示仍需巩固',
    'unknown': '现有证据不足，暂无法判断',
    'conflict': '不同作答证据不一致，仍需确认',
}


# 将单个知识点的画像状态转换为谨慎的掌握度描述。
def _mastery_text(states: Mapping[str, Any], concept_code: str) -> str:
    value = states.get(concept_code, {})
    state = str(value.get('state', 'unknown')).lower() if isinstance(value, Mapping) else 'unknown'
    return _STATE_TEXT.get(state, _STATE_TEXT['unknown'])


# 按用户指定句式生成推荐文案，同时逐项保留知识点与掌握度的对应关系。
def build_student_recommendation_reason(
    concept_ids: Sequence[str],
    profile: Mapping[str, Any],
    catalog: Mapping[str, Any],
) -> str:
    concepts = catalog.get('concepts', {})
    states = profile.get('states', {})
    if not isinstance(concepts, Mapping) or not isinstance(states, Mapping):
        raise ValueError('画像或知识目录缺少知识点状态')
    details = []
    labels = []
    for code in concept_ids:
        label = concepts.get(code)
        if not isinstance(code, str) or not isinstance(label, str) or not label.strip():
            raise ValueError(f'推荐知识点不在冻结目录中: {code}')
        labels.append(label)
        details.append(f'{label}：{_mastery_text(states, code)}')
    if not labels:
        raise ValueError('推荐文案至少需要一个知识点')
    return (
        f"本次推荐的题包含{'、'.join(labels)}知识点。"
        f"根据你以往的做题历史，你对这些知识点的掌握度为：{'；'.join(details)}。"
        '故推荐这些练习。'
    )
