"""Teacher-owned textbook imports. Local task runner, course-scoped PostgreSQL state."""
from __future__ import annotations
import asyncio
import base64
from contextlib import aclosing
import hashlib
import json
from pathlib import Path
import sys
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from src.core.events.database import get_db_session
from src.education.security import require_actor, require_current_actor, require_course, fail
from src.education import business as b, textbook_review as review
from src.education.business_routes import safe

router = APIRouter(prefix='/courses/{course_id}/textbooks')
DEMO = Path(__file__).resolve().parents[6]
SAMPLES = DEMO/'deliverables/03-demo'
MAX_BYTES = 10 * 1024 * 1024


async def access(db, actor, course):
    if actor.role != 'teacher':
        fail('SCOPE_DENIED',403)
    await require_course(db,actor,course,action='content.edit')


async def points(db, actor, course):
    # Course-scoped aliases come from teacher-confirmed, non-archived snapshots.
    # Knowledge points are immutable. A new textbook revision never rewrites old questions.
    return b.clean(await b.rows(db, """
        WITH snapshots AS (
            SELECT DISTINCT ON (v.resource_id) v.source_manifest
            FROM ea.resource_version v JOIN ea.resource r ON r.id=v.resource_id
            WHERE v.org_id=:org AND v.course_id=:course AND r.archived_at IS NULL
              AND v.source_manifest ? 'textbook_task_id'
            ORDER BY v.resource_id, v.version DESC
        ), names AS (
            SELECT entry->>'knowledge_point_id' AS kp, jsonb_agg(DISTINCT alias) AS aliases
            FROM snapshots, jsonb_array_elements(source_manifest->'confirmed') entry,
                 jsonb_array_elements_text(entry->'aliases') alias
            GROUP BY entry->>'knowledge_point_id'
        )
        SELECT p.id,p.code,p.label,coalesce(n.aliases, '[]'::jsonb) AS aliases
        FROM ea.knowledge_point p LEFT JOIN names n ON n.kp=p.id::text
        WHERE p.org_id=:org AND p.course_id=:course ORDER BY p.code,p.version""",
        org=actor.org_id,course=course))


async def payload(request, limit=40000):
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body)>limit:
            fail('BODY_TOO_LARGE',413,'文件或请求过大')
    try:
        data = json.loads(body)
        if not isinstance(data,dict):
            raise ValueError()
        return data
    except (ValueError,RecursionError):
        fail('INVALID_REQUEST',422)


FILTER = """ FROM ea.task_run WHERE org_id=:org AND course_id=:course AND requested_by=:actor
             AND operation='parse' AND input_refs->>'textbook'='true' """
FIELDS = """SELECT id,execution_epoch,result_refs,lease_until<=clock_timestamp() expired """


async def read(db, actor, course, task, lock=False):
    await access(db,actor,course)
    return b.must(await b.one(db,FIELDS+FILTER+' AND id=:id'+(' FOR UPDATE' if lock else ''),
        org=actor.org_id,course=course,actor=actor.principal_id,id=task))


def summary(row):
    book = row['result_refs']
    status = book['status']
    error = book.get('error')
    if row['expired'] and status=='parsing':
        status = 'failed'
        error = ('任务超时，调用结果未知，请联系管理员核查，勿重复提交'
                 if book.get('mode') == 'live' else '解析中断，可从已上传的教材恢复')
    return dict(id=str(row['id']),title=book['title'],status=status,error=error,
                point_ids=list(dict.fromkeys(i['knowledge_point_id'] for i in book['items'] if i['status']=='confirmed')),
                etag=b.etag(row['execution_epoch']),chapter_count=len(book.get('chapters',[])),
                can_resume=bool(row['expired'] and book['status']=='parsing' and book.get('mode')!='live'),
                extraction_mode=book.get('mode'), budget_limit=book.get('budget_limit'),
                spent=book.get('spent') if not book.get('billing_unknown') else None,
                progress=book['progress'],source_version_id=book.get('source_version_id'),
                confirmed_count=sum(i['status']=='confirmed' for i in book['items']),
                pending_count=sum(i['status'] in ('pending','review') for i in book['items']))


async def update(db, row, book):
    state = {'parsing':'running','failed':'failed'}.get(book['status'],'succeeded')
    await b.execute(db,"""UPDATE ea.task_run SET result_refs=CAST(:result AS jsonb),
        execution_epoch=execution_epoch+1, status=:state, updated_at=now(),
        error_code=:error, completed_at=CASE WHEN :busy THEN NULL ELSE now() END,
        lease_until=CASE WHEN :busy THEN now()+interval '15 minutes' ELSE NULL END
        WHERE id=:id""",result=b.canonical(book),state=state,id=row['id'],
        error='TEXTBOOK_FAILED' if state=='failed' else None,busy=state=='running')


@router.get('')
@safe
async def books(course_id:int,actor=Depends(require_actor),db=Depends(get_db_session)):
    await access(db,actor,course_id)
    rows = await b.rows(db,FIELDS+FILTER+' ORDER BY created_at DESC',
                        org=actor.org_id,course=course_id,actor=actor.principal_id)
    return {'books':[summary(row) for row in rows]}


@router.post('')
@safe
async def upload(course_id:int,request:Request,background_tasks:BackgroundTasks,
                 actor=Depends(require_actor),db=Depends(get_db_session)):
    await access(db,actor,course_id)
    data = await payload(request,14*1024*1024)
    try:
        title = review.clean(data.get('title'),160)
        raw = base64.b64decode(data['pdf_base64'],validate=True)
        if not raw.startswith(b'%PDF-') or len(raw)>MAX_BYTES:
            raise ValueError()
    except (ValueError,KeyError,TypeError):
        fail('INVALID_PDF',422,'请填写教材名称并上传不超过 10 MB 的 PDF')
    task = str(uuid4())
    version = hashlib.sha256(raw).hexdigest()
    async def create():
        await b.execute(db,"""INSERT INTO ea.task_run
            (id,org_id,course_id,requested_by,operation,idempotency_key,input_hash,input_refs,
             result_refs,status,attempt_count,max_attempts,lease_until)
            VALUES(:id,:org,:course,:actor,'parse',:key,:hash,CAST(:inputs AS jsonb),
             CAST(:result AS jsonb),'running',1,1,now()+interval '15 minutes')""",
            id=task,org=actor.org_id,course=course_id,actor=actor.principal_id,
            key='textbook:'+request.headers['idempotency-key'],hash=version,
            inputs=b.canonical(dict(textbook=True,pdf=data['pdf_base64'])),
            result=b.canonical(dict(title=title,version=version,status='parsing',items=[],progress=5)))
        return {'id':task}
    result = await b.write_once(db,actor,request,'textbook.upload',dict(title=title,version=version),course_id,create)
    if result['id']==task:
        background_tasks.add_task(worker,actor,course_id,task,0,raw)
    return summary(await read(db,actor,course_id,result['id']))


@router.get('/{task}')
@safe
async def detail(course_id:int,task:UUID,chapter:int=0,q:str='',status:str='',page:int=1,size:int=20,
                 actor=Depends(require_actor),db=Depends(get_db_session)):
    row = await read(db,actor,course_id,task)
    book = row['result_refs']
    if size not in (20,50,100) or page<1 or chapter<0 or len(q)>200:
        fail('INVALID_PAGE',422)
    items = review.scope(book['items'],chapter,q,status)
    return dict(**summary(row),items=items[(page-1)*size:page*size],page=page,size=size,total=len(items),
                chapters=book.get('chapters',[]),page_count=len(book.get('pages',[])),
                blanks=[p['page'] for p in book.get('pages',[]) if not p['paragraphs']],
                can_extract=book['status']=='ready' or (book['status']=='failed' and book.get('mode')=='saved'),
                version=book['version'],pdf_url=f'/api/v1/education/courses/{course_id}/textbooks/{task}/pdf',
                eligible_count=sum(i['status']=='pending' for i in items),
                filtered_count=sum(i['status'] in ('pending','review') for i in items),
                confirmed=review.occurrences(book))


@router.get('/{task}/export')
@safe
async def export(course_id:int,task:UUID,actor=Depends(require_actor),db=Depends(get_db_session)):
    book = (await read(db,actor,course_id,task))['result_refs']
    return dict(title=book['title'],version=book['version'],chapters=book.get('chapters',[]),
                items=book['items'],confirmed=review.occurrences(book))


@router.get('/{task}/pages/{page}')
@safe
async def page_text(course_id:int,task:UUID,page:int,actor=Depends(require_actor),db=Depends(get_db_session)):
    book = (await read(db,actor,course_id,task))['result_refs']
    return b.must(next((p for p in book.get('pages',[]) if p['page']==page),None))


@router.get('/{task}/pdf')
@safe
async def pdf(course_id:int,task:UUID,actor=Depends(require_actor),db=Depends(get_db_session)):
    await read(db,actor,course_id,task)
    data = await b.one(db,"SELECT input_refs->>'pdf' pdf FROM ea.task_run WHERE id=:id",id=task)
    return Response(base64.b64decode(data['pdf']),media_type='application/pdf',
                    headers={'Cache-Control':'private, no-store','Content-Disposition':'inline; filename="chapter.pdf"'})

def process(book, raw, task):
    for folder in (DEMO.parents[1],DEMO/'integration'):
        if str(folder) not in sys.path:
            sys.path.append(str(folder))
    from textbook_extract import parse_pdf, extract
    if raw is not None:
        parsed = parse_pdf(raw)
        if not any(p['paragraphs'] for p in parsed['pages']):
            raise ValueError('未提取到文字，请换用文字版 PDF')
        book.update(pages=parsed['pages'],chapters=parsed['chapters'],status='ready',progress=40)
        if not book['chapters']:
            book['chapters']=[dict(title=book['title'],start=1,end=len(book['pages']))]
        return
    start,end = book['start'],book['end']
    if book['mode']=='saved':
        if hashlib.sha256((SAMPLES/'think-java-5.pdf').read_bytes()).hexdigest()!=book['version']:
            raise ValueError('离线回放仅适用于样章原版')
        candidates = json.loads((SAMPLES/'textbook-candidates.json').read_text(encoding='utf8'))
        candidates = [c for c in candidates if start<=c['page']<=end]
    else:
        from generation.budget import GenerationBudget,tariff
        from profiling.api_client import read_env
        env = b.generation_env_file()
        pricing = tariff(read_env(env))
        if b.digest(pricing)!=book['pricing_hash']:
            raise ValueError('价格配置已变化')
        budget = GenerationBudget.create(Path.home()/'.local/state/education-v2-generation'/str(task)/'textbook.sqlite3',
                                         book['budget_limit'],pricing)
        try:
            candidates = extract(book,start,end,env,budget=budget)
        finally:
            occupied, error = budget.state()
            book['spent'] = str(occupied)
            book['billing_unknown'] = bool(error)
    if not candidates:
        raise ValueError('所选页没有候选知识点，请核对范围')
    book['items'] = [review.locate(book,c) for c in candidates]
    for i,item in enumerate(book['items'],1):
        item['candidate_code'] = f"{book['version'][:12]}-{start}-{end}-{i:04}"
    book.update(status='pending',progress=100)


async def worker(actor, course, task, epoch, raw=None):
    async with aclosing(get_db_session()) as sessions:
        db = await anext(sessions)
        active = await require_current_actor(db,actor)
        row = await read(db,active,course,task)
        if row['execution_epoch']!=epoch or row['expired']:
            return
        book = row['result_refs']
        if book.get('mode')=='live':
            await require_course(db,active,course,action='content.generate')
            rules = await b.current_policy(db,active,course)
            if book['budget_limit']>rules['maximum_task_budget'] or 'research_generator' not in rules['allowed_generation_modes']:
                book.update(status='failed',error='课程策略已变更',progress=0)
                await update(db,row,book)
                await db.commit()
                return
        await db.rollback()
        try:
            await asyncio.to_thread(process,book,raw,task)
        except Exception as exc:
            msg = '解析失败，请检查文字版 PDF 和解析依赖' if raw else '提取失败，请核查模型配置与调用记录，勿重复计费'
            if raw and isinstance(exc,ValueError):
                msg='无法读取文字，请换用未加密的文字版 PDF'
            if book.get('mode')=='saved':
                msg='离线回放仅适用于原版样章，请检查教材和页码范围'
            book.update(status='failed',error=msg,progress=0)
        active = await require_current_actor(db,actor)
        row = await read(db,active,course,task,True)
        if row['execution_epoch']!=epoch or row['expired']:
            return
        if book['status']=='pending':
            review.suggest(book,await points(db,actor,course))
        await update(db,row,book)
        await db.commit()


async def bind(db, actor, course, item, existing, point_id):
    if not item['verified']:
        raise ValueError('请先修正页码、段落和摘录')
    if point_id:
        point = next((p for p in existing if p['id']==point_id),None)
        if not point:
            raise ValueError('请选择本课程的知识点')
        if any(review.conflicts(n, label) for n in (item['name'], *item.get('aliases', []))
               for label in (point['label'], *point.get('aliases', []))):
            raise ValueError('逻辑与和逻辑或必须分别确认')
    else:
        if any(review.key(item['name']) in review.names(p) for p in existing):
            raise ValueError('存在同名知识点，请选择复用')
        point = b.clean(await b.one(db,"""INSERT INTO ea.knowledge_point
            (org_id,course_id,code,label,definition) VALUES(:org,:course,:code,:label,CAST(:definition AS jsonb))
            RETURNING id,code,label""",org=actor.org_id,course=course,code='textbook.'+uuid4().hex,
            label=item['name'],definition=b.canonical({'description':item['description']})))
        existing.append(point)
    item.update(status='confirmed',knowledge_point_id=point['id'],code=point['code'],label=point['label'])


async def snapshot(db, actor, course, task, book):
    policy = b.must(await b.one(db,"""SELECT id FROM ea.policy_version WHERE org_id=:org
        AND course_id=:course AND policy_type='course' ORDER BY version DESC LIMIT 1""",
        course=course,org=actor.org_id))
    await b.current_policy(db,actor,course,policy['id'])
    selected = review.occurrences(book)
    content = dict(title=book['title'],questions=[],source_refs=[],
                   knowledge_point_ids=list(dict.fromkeys(i['knowledge_point_id'] for i in selected)),
                   body_text='\n\n'.join(dict.fromkeys(
                        p['text'] for i in selected for p in review.passages(
                            book, i['page'], i['paragraph'], i.get('supporting_paragraphs', [])))))
    if not book.get('resource_id'):
        book['resource_id'] = str(uuid4())
        await b.execute(db,"""INSERT INTO ea.resource(id,org_id,course_id,kind,title,owner_id)
            VALUES(:id,:org,:course,'source_text',:title,:actor)""",id=book['resource_id'],
            org=actor.org_id,course=course,title=book['title'],actor=actor.principal_id)
    version = str(uuid4())
    book['revision']=book.get('revision',0)+1
    manifest = dict(textbook_task_id=str(task),version=book['version'],confirmed=selected,chapters=book['chapters'])
    await b.execute(db,"""INSERT INTO ea.resource_version(id,org_id,course_id,resource_id,version,
        previous_version_id,policy_version_id,content,content_hash,processing_state,generation_mode,
        provenance,forced_review,created_by,source_manifest)
        VALUES(:id,:org,:course,:resource,:rev,:prev,:policy,CAST(:content AS jsonb),:hash,'ready',
        'upload','demo',true,:actor,CAST(:manifest AS jsonb))""",id=version,org=actor.org_id,
        course=course,resource=book['resource_id'],rev=book['revision'],prev=book.get('source_version_id'),
        policy=policy['id'],content=b.canonical(content),hash=b.digest(content),actor=actor.principal_id,
        manifest=b.canonical(manifest))
    book['source_version_id']=version


@router.post('/{task}/actions')
@safe
async def actions(course_id:int,task:UUID,request:Request,background_tasks:BackgroundTasks,
                  actor=Depends(require_actor),db=Depends(get_db_session)):
    await access(db,actor,course_id)
    data = await payload(request)
    action = data.get('action')
    schedule = []
    async def change():
        row = await read(db,actor,course_id,task,True)
        b.matching(request,b.etag(row['execution_epoch']))
        book = row['result_refs']
        if action=='resume':
            # A new epoch invalidates any late result from the previous worker.
            # Never automatically replay model requests with an uncertain outcome.
            if not summary(row)['can_resume']:
                fail('TEXTBOOK_LOCKED',409,'只允许恢复已超时的本地解析或免费回放')
            raw = None
            if book.get('mode') != 'saved':
                stored = await b.one(db, "SELECT input_refs->>'pdf' pdf FROM ea.task_run WHERE id=:id",id=task)
                raw = base64.b64decode(stored['pdf'], validate=True)
                if hashlib.sha256(raw).hexdigest() != book['version']:
                    fail('SOURCE_MISMATCH',409,'上传文件与教材版本不符')
            book['error'] = None
            schedule.append((row['execution_epoch']+1, raw))
        elif action=='extract':
            if book['status']!='ready' and not (book['status']=='failed' and book.get('mode')=='saved'):
                fail('TEXTBOOK_LOCKED',409,'请勿重复提取')
            start,end = data.get('start'),data.get('end')
            if type(start) is not int or type(end) is not int or not 1<=start<=end<=len(book['pages']):
                raise ValueError('请检查起止页')
            if 'chapters' in data:
                book['chapters']=review.chapter_ranges(data['chapters'],len(book['pages']),start,end)
            if not any(p['paragraphs'] for p in book['pages'][start-1:end]):
                raise ValueError('所选范围没有可用文字')
            if data.get('mode')=='live':
                if sum(len(f"{pg['page']}.{p['number']} {p['text']}\n")
                       for pg in book['pages'][start-1:end] for p in pg['paragraphs']) > 40001:
                    raise ValueError('请缩小选页范围，每次最多发送四万字')
                await require_course(db,actor,course_id,action='content.generate')
                rules = await b.current_policy(db,actor,course_id)
                if (not b.generation_env_file() or rules['maximum_task_budget']<=0
                        or 'research_generator' not in rules['allowed_generation_modes']
                        or data.get('confirm_paid') is not True):
                    fail('EXECUTION_NOT_AUTHORIZED',403,'需配置生成模型、课程额度并确认付费')
                from generation.budget import allowance, tariff
                from profiling.api_client import read_env
                try:
                    limit = data.get('budget_limit')
                    allowance(limit)
                    if not isinstance(limit,(int,float)) or limit>rules['maximum_task_budget']:
                        raise ValueError()
                    book.update(budget_limit=limit,pricing_hash=b.digest(tariff(read_env(b.generation_env_file()))))
                except (ValueError,OSError):
                    fail('INVALID_BUDGET',422,'请检查课程额度和服务端生成模型单价')
            elif data.get('mode')!='saved':
                raise ValueError('请选择提取方式')
            book.update(status='parsing',progress=55,start=start,end=end,mode=data['mode'],error=None)
            schedule.append((row['execution_epoch']+1, None))
        else:
            if book['status']!='pending':
                fail('TEXTBOOK_LOCKED',409)
            await b.execute(db,'SELECT pg_advisory_xact_lock(hashtextextended(:key,0))',
                            key=f'textbook:{actor.org_id}:{course_id}')
            existing = await points(db,actor,course_id)
            previous = {r['id']:r['match_id'] for r in book['items'] if r['status']=='pending'}
            review.suggest(book,existing)
            if action=='confirm':
                item = review.editable(book,data.get('id'))
                await bind(db,actor,course_id,item,existing,data.get('knowledge_point_id'))
            elif action=='batch':
                if 'ids' not in data and 'chapter' not in data:
                    raise ValueError('请明确选择本章或全书')
                selected = review.eligible(book['items'],data)
                if any(previous.get(r['id'])!=r['match_id'] for r in selected):
                    fail('MATCH_CHANGED',409,'匹配建议已更新，请先逐条核对')
                if not selected:
                    raise ValueError('没有可批量通过的无争议条目')
                for item in selected:
                    await bind(db,actor,course_id,item,existing,item['match_id'])
            else:
                review.modify(book,data)
            review.suggest(book,existing)
            if action in ('confirm','batch') or (action=='merge' and any(
                    i['id']==data.get('target_id') and i['status']=='confirmed' for i in book['items'])):
                await snapshot(db,actor,course_id,task,book)
        await update(db,row,book)
        return {'id':str(task)}
    try:
        await b.write_once(db,actor,request,'textbook.action',data,course_id,change)
    except ValueError as exc:
        fail('INVALID_TEXTBOOK',422,str(exc))
    if schedule:
        background_tasks.add_task(worker,actor,course_id,task,*schedule[0])
    return summary(await read(db,actor,course_id,task))
