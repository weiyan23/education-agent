"""Course-local candidate review. Match suggestions are replaceable demo data."""
from uuid import uuid4
import unicodedata


def key(name):
    return ''.join(unicodedata.normalize('NFKC', name).casefold().split())


def clean(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '\0' in value:
        raise ValueError(f'请填写有效文本，最多 {limit} 字')
    return value.strip()


def passages(book, page, paragraph, supporting):
    """Resolve only teacher-selected numbers against the stored PDF, never client text."""
    if not isinstance(supporting, list) or len(supporting) > 20 or any(type(n) is not int or n < 1 for n in supporting):
        raise ValueError('请在同页选择最多 20 个辅助段落')
    numbers = set(supporting) | {paragraph}
    rows = [p for pg in book['pages'] if pg['page'] == page for p in pg['paragraphs'] if p['number'] in numbers]
    if set(supporting) - {p['number'] for p in rows}:
        raise ValueError('辅助段落不在该页中')
    return rows


def locate(book, data, identity=None):
    page, paragraph = data.get('page'), data.get('paragraph')
    quote = clean(data.get('quote') or '待补充', 2000)
    if type(page) is not int or type(paragraph) is not int:
        raise ValueError('页码与段落号必须为整数')
    support = data.get('supporting_paragraphs', [])
    refs = passages(book, page, paragraph, support)
    original = next((p['text'] for p in refs if p['number'] == paragraph), '')
    chapter = next((i for i, c in enumerate(book['chapters'],1) if c['start'] <= page <= c['end']), 0)
    within = book['start'] <= page <= book['end']
    return dict(id=identity or str(uuid4()), name=clean(data.get('name'),120),
                description=clean(data.get('description'),1500), page=page, paragraph=paragraph,
                quote=quote, original=original, chapter=chapter,
                supporting_paragraphs=sorted(set(support) - {paragraph}),
                passages=refs,
                chapter_title=book["chapters"][chapter-1]["title"] if chapter else book["title"],
                verified=bool(within and chapter and original and ''.join(quote.split()) in ''.join(original.split()) and data.get('quote')
                              and data.get('verified', True)), status='review',
                knowledge_point_id=None, code=None)


def conflicts(left, right):
    # Explicit negation of two easily confused but different Java concepts.
    operators = {'逻辑与': 'and', '与运算': 'and', '&&': 'and',
                 '逻辑或': 'or', '或运算': 'or', '||': 'or'}
    a, b = operators.get(key(left)), operators.get(key(right))
    return bool(a and b and a != b)


def names(point):
    return {key(n) for n in (point['label'], *point.get('aliases', []))}


def suggest(book, points, aliases=None):
    aliases = aliases or {}
    by_name = {}
    for p in points:
        for n in names(p):
            by_name.setdefault(n, []).append(p)
    counts = {}
    for r in book['items']:
        if r['status'] != 'removed':
            k = key(r['name'])
            counts[k] = counts.get(k, 0) + 1
    for item in book['items']:
        if item['status'] in ('confirmed','removed'):
            continue
        name = key(item['name'])
        matches = by_name.get(name, [])
        similar = [p for p in points if p['code'] in aliases.get(name, [])]
        others = counts.get(name, 0) > 1
        match = 'conflict' if len(matches)>1 else 'duplicate' if others else (
            'reuse' if matches else 'duplicate' if similar else 'new')
        target = (matches or similar or [{}])[0]
        item.update(match=match, match_id=target.get('id'), match_label=target.get('label'),
                    status='pending' if item['verified'] and match=='reuse' else 'review')


def scope(items, chapter=0, q='', status=''):
    if type(chapter) is not int or chapter < 0 or not isinstance(q,str) or len(q)>200:
        raise ValueError('章节或检索词无效')
    return [r for r in items if (not chapter or chapter==r['chapter'])
            and (not status or status==r['status'])
            and (status or r['status']!='removed')
            and key(q) in key(r['name']+' '+r['description'])]


def eligible(items, command):
    selected = scope(items,command.get('chapter',0),command.get('q',''),command.get('status',''))
    ids = command.get('ids')
    if ids is not None:
        if not isinstance(ids,list) or not ids or not all(isinstance(i,str) for i in ids):
            raise ValueError('请选择条目')
        selected = [r for r in selected if r['id'] in ids]
        if len(selected)!=len(ids):
            raise ValueError('选择范围已变化，请刷新')
    return [r for r in selected if r['status']=='pending' and r['verified'] and r['match']=='reuse']


def editable(book, identity):
    row = next((r for r in book['items'] if r['id']==identity),None)
    if not row or row['status'] not in ('pending','review'):
        raise ValueError('仅能处理尚未确认的条目')
    return row


def modify(book, data):
    action = data['action']
    if action=='add':
        if len(book['items'])>=2000:
            raise ValueError('候选数量达到上限')
        updated = locate(book,data)
        if not updated['verified']:
            raise ValueError('补充条目必须定位到本次范围内的原文')
        book['items'].append(updated)
        return
    item = editable(book,data.get('id'))
    if action=='edit':
        # Editing a label must not silently clear an extraction warning.
        fields = ('page', 'paragraph', 'quote')
        changed = any(item[k] != data.get(k) for k in fields)
        checked = data.get('confirm_source') is True
        edit = dict(data, verified=item['verified'] or changed or checked)
        if 'supporting_paragraphs' not in edit and item['page'] == data.get('page'):
            edit['supporting_paragraphs'] = item.get('supporting_paragraphs', [])
        updated = locate(book, edit, item['id'])
        if checked and not updated['verified']:
            raise ValueError('原文仍不匹配，请重新核对页码、段落和摘录')
        item.update(updated)
    elif action=='remove':
        item['status']='removed'
    elif action=='merge':
        target = next((r for r in book['items'] if r['id']==data.get('target_id')),None)
        if not target or target is item or target['status']=='removed':
            raise ValueError('请选择其他有效条目作为合并目标')
        if not item['verified']:
            raise ValueError('合并前请先核对所选条目的出处')
        if any(conflicts(n, m) for n in (item['name'], *item.get('aliases', []))
               for m in (target['name'], *target.get('aliases', []))):
            raise ValueError('逻辑与和逻辑或是不同知识点，不能合并')
        target['aliases'] = list(dict.fromkeys([*target.get('aliases', []), item['name'], *item.get('aliases', [])]))
        target.setdefault('merged_sources', []).append({k: item[k] for k in (
            'id', 'name', 'chapter', 'chapter_title', 'page', 'paragraph', 'quote', 'original', 'passages')})
        target['merged_sources'].extend(item.get('merged_sources', []))
        item.update(status='removed',merged_into=target['id'])
    else:
        raise ValueError('未知操作')

def chapter_ranges(chapters, total, start, end):
    if not isinstance(chapters,list) or not 1<=len(chapters)<=total:
        raise ValueError('请选择章节范围')
    result=[]
    previous=0
    for row in chapters:
        if not isinstance(row,dict):
            raise ValueError('无效章节')
        left,right=row.get('start'),row.get('end')
        if type(left) is not int or type(right) is not int or not previous<left<=right<=total:
            raise ValueError('请按页序填写章节，范围不能重叠或越界')
        result.append(dict(title=clean(row.get('title'),240),start=left,end=right))
        previous=right
    if sum(max(0,min(end,c['end'])-max(start,c['start'])+1) for c in result)!=end-start+1:
        raise ValueError('提取范围内的每一页都应有对应章节')
    return result


def occurrences(book):
    selected = []
    for item in book['items']:
        if item['status'] != 'confirmed':
            continue
        selected.append(item)
        for ref in item.get('merged_sources', []):
            # Each selected occurrence remains independently addressable in its own chapter.
            selected.append(dict(item, **ref, supporting_paragraphs=[
                p['number'] for p in ref['passages'] if p['number'] != ref['paragraph']]))
    return selected
