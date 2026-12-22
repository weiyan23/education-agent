"""Run only against a disposable V2 database. No network model or Java execution."""
import argparse
import base64
import json
import time
from pathlib import Path
from urllib.parse import urlparse

from test_v2_demo import ROOT, Acceptance
from test_mixed_assessments import publish, submit


def run(qa, review_only=False):
    teacher = 'teacher_a'
    for role in (teacher,'teacher_b','student_a','student_b'):
        qa.login(role)
    course = '/courses/'+str(qa.course['id'])
    base = course+'/textbooks'
    qa.course['policy_id']=qa.get(teacher,course)['policy_version_id']
    demo = ROOT/'deliverables/03-demo'
    data = dict(title='Think Java 第 5 章',pdf_base64=base64.b64encode(
        (demo/'think-java-5.pdf').read_bytes()).decode())

    def wait(task):
        for _ in range(80):
            result = qa.get(teacher,base+'/'+task['id'])
            if result['status']!='parsing':
                return result
            time.sleep(.2)
        raise AssertionError('timeout')

    def post(url, body, expected=200, etag=None, key=None):
        return qa.call(body.get('action', 'upload'),teacher,'POST',url,body,
                       key=key or qa.key(),etag=etag,expected=expected)

    failed = post(base,dict(data,pdf_base64=base64.b64encode(b'%PDF-bad').decode()))
    qa.check('failed parse survives refresh',wait(failed)['status']=='failed' and bool(wait(failed)['error']))
    nonce = qa.key()
    task = post(base,data,key=nonce)
    path = base+'/'+task['id']
    qa.check('parse scheduled',task['status']=='parsing')
    qa.check('same upload key reuses task',post(base,data,key=nonce)['id']==task['id'])
    qa.call('student denied','student_a','GET',path,expected=403)
    qa.call('teacher outside course denied','teacher_b','GET',path,expected=(403,404))
    qa.call('private parse references hidden',teacher,'GET','/tasks/'+task['id'],expected=(403,404))
    ready = wait(task)
    qa.check('pages extracted',ready['status']=='ready' and ready['page_count']>0)
    url = path+'/actions'
    cmd = dict(action='extract',start=1,end=ready['page_count'],mode='saved')
    post(url,dict(cmd,end=0),422,ready['etag'])
    post(url,dict(cmd,mode='live',confirm_paid=False),403,ready['etag'])
    post(url,cmd,etag=ready['etag'])
    post(url,cmd,409,ready['etag'])
    first = wait(task)
    qa.check('real candidates span pages',first['status']=='pending' and first['total']>20 and len(first['items'])==20)
    second = qa.get(teacher,path+'?page=2')
    qa.check('separate pages',bool(second['items']) and not ({x['id'] for x in first['items']} &
                                                             {x['id'] for x in second['items']}))
    for size in (50,100):
        qa.check('page size '+str(size),len(qa.get(teacher,path+'?size='+str(size))['items'])==min(size,first['total']))
    version = first['etag']
    def action(operation,**options):
        nonlocal version
        result = post(url,dict(action=operation,**options),etag=version)
        version = result['etag']
        return result
    def export():
        return qa.get(teacher,path+'/export')
    sample = next(x for x in export()['items'] if x['verified'])
    edit = {k:sample[k] for k in ('description','page','paragraph','quote')}
    action('add',name='教师补充项',**edit)
    item = export()['items'][-1]
    action('edit',id=item['id'],name='教师改名',**dict(edit,quote='不存在的原文段落 XYZ'))
    post(url,dict(action='confirm',id=item['id']),422,version)
    action('remove',id=item['id'])
    action('add',name='合并别名',**edit)
    action('merge',id=export()['items'][-1]['id'],target_id=sample['id'])
    qa.check('no implicit course associations',not export()['confirmed'])
    # Reimport after two teacher confirmations to exercise reuse on different pages.
    for name in ('端点比较','闭区间判断'):
        r = next(x for x in export()['items'] if x['name']==name)
        action('confirm',id=r['id'],knowledge_point_id=r['match_id'] if r['match_label']==name else None)
    copy_task = post(base,data)
    path = base+'/'+copy_task['id']
    url = path+'/actions'
    ready = wait(copy_task)
    post(url,cmd,etag=ready['etag'])
    version = wait(copy_task)['etag']
    pending = export()['items']
    ids = [r['id'] for r in pending if r['name'] in ('端点比较','闭区间判断')]
    qa.check('select two pages',pending.index(next(x for x in pending if x['id']==ids[0]))<20
             and pending.index(next(x for x in pending if x['id']==ids[1]))>=20)
    post(url,dict(action='batch',ids=ids,q='端点比较'),422,version)
    action('batch',ids=ids+[next(x['id'] for x in pending if not x['verified'])],chapter=1)
    qa.check('skip disputed candidates',len(export()['confirmed'])==2)
    if review_only:
        return
    task=post(base,data)
    path=base+'/'+task['id']
    url=path+'/actions'
    post(url,cmd,etag=wait(task)['etag'])
    version=wait(task)['etag']
    saved = json.loads((demo/'textbook-luna.json').read_text(encoding='utf8'))
    ids = []
    for spec in saved['items']:
        item = next(x for x in export()['items'] if all(x[k]==spec[k] for k in ('name','page','paragraph')))
        args = dict(id=item['id'])
        if item['match_label']==item['name']:
            args['knowledge_point_id']=item['match_id']
        current = action('confirm',**args)
        confirmed = next(x for x in export()['confirmed'] if x['id']==item['id'])
        ids.append(confirmed['knowledge_point_id'])
        if len(ids)==1:
            qa.check('partial confirmation available',current['source_version_id'] and current['pending_count']>0)
    qa.check('only selected points confirmed',len(export()['confirmed'])==4)
    expected = [('single_choice',2),('boolean',4),('short_answer',4),('code_text',10)]
    request = dict(mode='rule_template',saved_assessment='textbook-luna',budget_limit=0,max_attempts=1,
                   requirement='导入初测',source_version_id=current['source_version_id'],
                   policy_version_id=qa.course['policy_id'],knowledge_point_ids=list(dict.fromkeys(ids)),
                   assessment=dict(kind='exercise',difficulty='standard',
                       sections=[dict(type=t,count=1,points=p) for t,p in expected]))
    result = post(course+'/generation-runs',request,etag=qa.get(teacher,course)['etag'])
    draft = qa.get(teacher,'/resources/'+result['result_refs']['resource_id'])
    questions = draft['content']['questions']
    qa.check('requested questions and verified PDF evidence',
             [(q['type'],q['maximum_score']) for q in questions]==expected
             and all(q['knowledge_point_ids']==[identity] and 'PDF' in q['source_locator']
                     for q,identity in zip(questions,ids)))
    qa.check('boundary rubric','边界' in questions[3]['rubric'] and '4 分' in questions[3]['rubric'])
    version = draft['version']
    publication = publish(qa,version)
    criteria = [dict(criterion_id=f'c{i}',item_id=q['item_id'],description=q['rubric'],
                     maximum_score=q['maximum_score'],knowledge_point_ids=q['knowledge_point_ids'])
                for i,q in enumerate(questions,1)]
    binding = qa.make_binding(version['id'],publication['id'],
                              new_rubric=dict(criteria=criteria,maximum_score=20),label='exercise')
    submit(qa,binding,expected,'exercise')
    qa.completed=True
    qa.save()


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url',required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--review-only',action='store_true')
    args = parser.parse_args()
    url = urlparse(args.base_url)
    if url.scheme!='http' or url.hostname not in ('localhost','127.0.0.1'):
        parser.error('Only an isolated local instance is allowed')
    if args.output.exists() or not args.output.resolve().is_relative_to(ROOT/'.runtime'):
        parser.error('Choose a new report in .runtime')
    run(Acceptance(args.base_url,args.output),args.review_only)
