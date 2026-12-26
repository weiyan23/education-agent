"""Education demo business services, backed by immutable ea PostgreSQL facts.

Only deterministic rules run here. No model requests or student code execution.
Every query binds values; table names below are literals controlled by this module.
"""
from __future__ import annotations
import copy
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from jsonschema import Draft202012Validator, FormatChecker
from sqlalchemy import text
from src.education.security import require_course, allowed_class_ids, fail
from src.education import personal_practice as personal

SCHEMAS = json.loads(Path(__file__).with_name('business_schema.json').read_text(encoding='utf-8'))
CHECKER = FormatChecker()


# Published bindings keep the original title. Only legacy acceptance-run labels
# use the current assignment name so that existing attempts keep their binding.
BINDING_TITLE_SQL = """CASE WHEN ab.rules_snapshot->>'title' ~ '^验收演示 .+ [0-9]{8}T[0-9]{6}Z-[0-9a-f]+$'
    THEN COALESCE(NULLIF(a.title, ab.rules_snapshot->>'title'), v.content->>'title', a.title)
    ELSE COALESCE(ab.rules_snapshot->>'title', a.title, v.content->>'title') END"""


def visible_content(content, actor, *, attempted=False):
    if actor.role == 'student' and content:
        visible = {**content, 'source_refs': []}
        plan = content.get('assessment') or {}
        if not attempted and (plan.get('kind') == 'exam' or plan.get('duration_minutes')):
            return {**visible, 'body_text': '', 'questions': []}
        if 'questions' in content:
            visible['questions'] = [{k:v for k,v in q.items() if k not in ('source_locator', 'error_tags', 'error_subtype')}
                                    for q in content['questions']]
        return visible
    return content


def canonical(value):
    return json.dumps(jsonable_encoder(value),ensure_ascii=False,sort_keys=True,separators=(',',':'))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def clean(value):
    return jsonable_encoder(value)


def generation_env_file():
    configured = os.getenv('EA_GENERATION_ENV_FILE')
    if configured:
        path = Path(configured).expanduser()
        if path.is_absolute() and path.is_file():
            return path


def profiling_env_file():
    if os.getenv('EA_PROFILING_ENABLE_PAID') != '1':
        return None
    configured = os.getenv('EA_PROFILING_ENV_FILE')
    if configured:
        path = Path(configured).expanduser()
        if path.is_absolute() and path.is_file():
            return path


def profiling_fixture_enabled(course_id):
    return os.getenv('EA_PROFILING_FIXTURE_COURSE_ID') == str(course_id)


def demo_profile_autorun(course_id):
    return (profiling_fixture_enabled(course_id) and os.getenv('EA_DEMO_PROFILE_AUTORUN') == '1'
            and bool(os.getenv('EA_RECOMMENDATION_INPUT_STORE')) and bool(os.getenv('EA_RECOMMENDATION_STORE')))


def _integration_dir():
    return Path(__file__).resolve().parents[6] / 'integration'


def _profiling_storage_dir(org_id, course_id, student_id):
    configured = os.getenv('EA_PROFILING_STORAGE_DIR')
    base = Path(configured).expanduser() if configured else (Path.home() / '.local' / 'state' / 'education-v2-profiling')
    target = base / f'org-{org_id}-course-{course_id}-student-{student_id}'
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    return target


def etag(value):
    return '"' + str(value) + '"'


def validate(name, data):
    validator = Draft202012Validator(dict(SCHEMAS, **{'$ref':'#/components/schemas/'+name}), format_checker=CHECKER)
    if not validator.is_valid(data):
        fail('INVALID_REQUEST',422,'请求字段或格式不符合接口约定')
    return data


def policy_rules(policy):
    rules=policy['rules']
    validator=Draft202012Validator(dict(SCHEMAS, **{'$ref':'#/components/schemas/PolicyRules'}),format_checker=CHECKER)
    if validator.is_valid(rules):return rules
    # Historical seed policies remain immutable; they never gain permissive defaults.
    return {'allowed_generation_modes':['rule_template'],'required_checks':['schema','source_ready','scope','answer_consistency','rubric_bounds','boolean_truth_table'],'require_human_review':True,'allow_rule_auto_publish':False,'maximum_task_budget':0,'maximum_task_attempts':1,'allow_review':False}


# 在同一组织策略锁内核对课程规则、上级规则及指定版本。
async def current_policy(db,actor,course_id,policy_id=None):
    # Use the same organization policy lock as policy administration. Existing
    # attempts and their grading paths never call this: their rules stay frozen.
    await execute(db,'SELECT pg_advisory_xact_lock(hashtextextended(:key,0))',key='policy:'+str(actor.org_id))
    p=must(await one(db,"SELECT * FROM ea.policy_version WHERE org_id=:org AND course_id=:course AND policy_type='course' ORDER BY version DESC,created_at DESC LIMIT 1",org=actor.org_id,course=course_id))
    if policy_id is not None and str(p['id'])!=str(policy_id):fail('POLICY_VERSION_CONFLICT',409,'请刷新并使用当前课程策略；历史作答仍使用原冻结策略')
    global_policy=must(await one(db,"SELECT id FROM ea.policy_version WHERE org_id=:org AND course_id IS NULL AND policy_type='global' ORDER BY version DESC,created_at DESC LIMIT 1",org=actor.org_id))
    if p['parent_policy_id']!=global_policy['id']:fail('POLICY_PARENT_STALE',409,'全局策略已更新，请先追加与当前全局规则对齐的课程策略；历史作答不受影响')
    return policy_rules(p)


async def rows(db, sql, **values):
    result = await db.execute(text(sql),values)
    return [dict(r) for r in result.mappings().all()]


async def one(db, sql, **values):
    result = await rows(db,sql,**values)
    return result[0] if result else None


async def execute(db, sql, **values):
    return await db.execute(text(sql),values)


def must(row):
    if not row:fail('NOT_FOUND',404,'对象不存在或不可访问')
    return row


def matching(request, actual):
    supplied=request.headers.get('if-match')
    if supplied is None:fail('PRECONDITION_REQUIRED',428,'请刷新页面后重试')
    if supplied != actual:fail('VERSION_CONFLICT',409,'内容已更新，请刷新后重试')


async def write_once(db,actor,request,operation,data,course_id,change):
    key=request.headers.get('idempotency-key','')
    if not 1<=len(key)<=120:fail('IDEMPOTENCY_KEY_REQUIRED',400,'缺少合法的请求幂等键')
    request_hash=digest({'path':request.url.path,'body':data,'if_match':request.headers.get('if-match')})
    identity=str(actor.principal_id)+':'+operation+':'+key
    await execute(db,'SELECT pg_advisory_xact_lock(hashtextextended(:identity,0))',identity=str(actor.org_id)+':'+identity)
    old=await one(db,"SELECT payload FROM ea.outbox_event WHERE org_id=:org AND event_type='command.receipt' AND deduplication_key=:key",org=actor.org_id,key=identity)
    if old:
        if old['payload']['request_hash']!=request_hash:fail('IDEMPOTENCY_CONFLICT',409,'同一请求标识不能用于不同内容')
        return old['payload']['result_refs']
    result=clean(await change())
    # The command functions return IDs/versions only, never answer text or secrets.
    await execute(db,"INSERT INTO ea.outbox_event(org_id,course_id,event_type,aggregate_type,aggregate_id,deduplication_key,payload,published_at) VALUES(:org,:course,'command.receipt','command',:id,:key,CAST(:payload AS jsonb),now())",org=actor.org_id,course=course_id,id=str(uuid4()),key=identity,payload=canonical({'request_hash':request_hash,'result_refs':result}))
    await execute(db,"INSERT INTO ea.audit_event(org_id,course_id,actor_id,action,target_type,target_id,request_id,reason_code,metadata) VALUES(:org,:course,:actor,:action,'command',:target,:request,'USER_COMMAND','{}')",org=actor.org_id,course=course_id,actor=actor.principal_id,action=operation,target=request.url.path,request=str(uuid4()))
    await db.commit()
    return result


async def course_row(db,actor,course_id,action=None,student_id=None,class_id=None):
    await require_course(db,actor,course_id,action=action,student_id=student_id,class_id=class_id)
    return must(await one(db,'SELECT id,org_id,course_uuid,name,description,learnings,published,update_date FROM public.course WHERE id=:id AND org_id=:org',id=course_id,org=actor.org_id))


def course_etag(row):return etag(digest({'id':row['id'],'updated':row['update_date']})[:24])


async def course_summary(db,actor,c):
    classes=await allowed_class_ids(db,actor,c['id'])
    grants=await rows(db,"SELECT DISTINCT action FROM ea.action_grant WHERE org_id=:org AND principal_id=:actor AND course_id=:course AND revoked_at IS NULL AND starts_at<=now() AND (expires_at IS NULL OR expires_at>now())",org=actor.org_id,actor=actor.principal_id,course=c['id']) if actor.role=='teacher' else []
    return {'id':c['id'],'org_id':c['org_id'],'course_uuid':c['course_uuid'],'name':c['name'],'published':c['published'],'class_ids':classes,'allowed_actions':[g['action'] for g in grants],'etag':course_etag(c)}


async def courses(db,actor):
    if actor.role=='admin':return {'items':[],'page':{'has_more':False,'next_cursor':None}}
    result=[]
    for c in await rows(db,'SELECT id,org_id,course_uuid,name,published,update_date FROM public.course WHERE org_id=:org ORDER BY id',org=actor.org_id):
        try:
            await require_course(db,actor,c['id'])
        except HTTPException as e:
            if e.status_code==403:continue
            raise
        result.append(await course_summary(db,actor,c))
    listing = {'items': result, 'page': {'has_more': False, 'next_cursor': None}}
    if actor.role == 'student' and result:
        allowed = {str(c['id']): c['class_ids'] for c in result}
        draft = await one(db, """SELECT a.id FROM ea.attempt a
            JOIN ea.assignment_recipient rec ON rec.id=a.recipient_id AND rec.student_id=a.student_id
            JOIN ea.assignment_binding ab ON ab.id=rec.binding_id AND ab.id=a.binding_id
            JOIN ea.resource_version v ON v.id=a.resource_version_id AND v.id=ab.resource_version_id
            JOIN ea.resource r ON r.id=v.resource_id
            JOIN ea.publication_event pub ON pub.id=ab.publication_event_id
            LEFT JOIN ea.resubmission_grant g ON g.id=a.resubmission_grant_id AND g.recipient_id=rec.id
            WHERE a.org_id=:org AND a.student_id=:student AND a.status='draft' AND ab.status='assigned'
              AND (ab.rules_snapshot->'personal_practice' IS NULL OR EXISTS (
                    SELECT 1 FROM ea.assignment_binding src
                    WHERE src.id=CAST(ab.rules_snapshot->'personal_practice'->>'source_binding_id' AS uuid)
                      AND src.status='assigned' AND src.publication_event_id=ab.publication_event_id))
               AND (COALESCE((ab.rules_snapshot->>'duration_minutes')::integer, 0)=0
                   OR clock_timestamp() < a.created_at + (ab.rules_snapshot->>'duration_minutes')::integer * interval '1 minute')
              AND (CAST(:allowed AS jsonb)->CAST(ab.course_id AS text)) @> jsonb_build_array(ab.usergroup_id)
              AND r.archived_at IS NULL AND pub.action='publish' AND NOT EXISTS (
                  SELECT 1 FROM ea.publication_event newer WHERE newer.resource_version_id=v.id
                    AND newer.usergroup_id=ab.usergroup_id AND newer.event_no>pub.event_no)
              AND ((a.resubmission_grant_id IS NULL AND now() BETWEEN ab.opens_at AND ab.due_at)
                   OR (g.revoked_at IS NULL AND now()>=g.starts_at AND now()<g.expires_at
                       AND a.grant_slot BETWEEN 1 AND g.allowed_attempts))
            ORDER BY a.updated_at DESC,a.id LIMIT 1""", org=actor.org_id, student=actor.user_id,
            allowed=canonical(allowed))
        if draft:
            listing['resume_attempt_id'] = str(draft['id'])
    return listing


async def resource_version(db,actor,version_id,action=None):
    v=must(await one(db,'SELECT v.*,r.title,r.kind,r.archived_at FROM ea.resource_version v JOIN ea.resource r ON r.id=v.resource_id WHERE v.id=:id AND v.org_id=:org',id=version_id,org=actor.org_id))
    await require_course(db,actor,v['course_id'],action=action)
    if actor.role=='student':
        class_ids=await allowed_class_ids(db,actor,v['course_id'])
        events=await rows(db,'SELECT DISTINCT ON(usergroup_id) usergroup_id,action FROM ea.publication_event WHERE resource_version_id=:id ORDER BY usergroup_id,event_no DESC',id=version_id)
        if v['archived_at'] or not any(e['action']=='publish' and e['usergroup_id'] in class_ids for e in events):fail('SCOPE_DENIED',403,'资料尚未向你发布')
    return v


async def version_summary(db,v,class_ids=None):
    checks=await rows(db,'SELECT id,check_kind,verdict,created_at FROM ea.content_check WHERE resource_version_id=:id ORDER BY created_at DESC',id=v['id'])
    events=await rows(db,'SELECT DISTINCT ON(usergroup_id) id,usergroup_id,action,event_no,created_at FROM ea.publication_event WHERE resource_version_id=:id ORDER BY usergroup_id,event_no DESC',id=v['id'])
    if class_ids is not None:events=[e for e in events if e['usergroup_id'] in class_ids]
    summary={k:v[k] for k in ['id','resource_id','course_id','version','processing_state','generation_mode','provenance','forced_review','content_hash','policy_version_id']}
    summary.update(title=(v['content'] or {}).get('title') or v['title'],kind=v['kind'],validation_verdict=next((c['verdict'] for c in checks if c['check_kind']=='deterministic'),None),review_verdict=next((c['verdict'] for c in checks if c['check_kind']=='human_review'),None),publication_action='publish' if any(e['action']=='publish' for e in events) else ('withdraw' if events else None),etag=etag(v['version']))
    return clean(summary),clean(checks),clean(events)


async def get_resource(db,actor,resource_id):
    r=must(await one(db,'SELECT * FROM ea.resource WHERE id=:id AND org_id=:org',id=resource_id,org=actor.org_id))
    await require_course(db,actor,r['course_id'])
    versions=await rows(db,'SELECT v.*,r.title,r.kind,r.archived_at FROM ea.resource_version v JOIN ea.resource r ON r.id=v.resource_id WHERE resource_id=:id ORDER BY version DESC',id=resource_id)
    selected=None
    for v in versions:
        try:selected=await resource_version(db,actor,v['id']);break
        except HTTPException as e:
            if e.status_code==403 and actor.role=='student':continue
            raise
    if selected is None:fail('SCOPE_DENIED',403,'没有可访问的已发布版本')
    classes=await allowed_class_ids(db,actor,r['course_id'])
    summary,checks,events=await version_summary(db,selected,classes)
    result={'resource_id':r['id'],'course_id':r['course_id'],'title':summary['title'],'kind':r['kind'],'version':summary,'content':visible_content(selected['content'],actor),'etag':etag(selected['version'])}
    if actor.role=='teacher':
        await require_course(db,actor,r['course_id'],action='content.read')
        result.update(restricted_content=selected['restricted_content'],checks=checks,publication_events=events,version_history=[(await version_summary(db,v,classes))[0] for v in versions])
        source_materials=[]
        for ref in selected['content'].get('source_refs',[]):
            source=await resource_version(db,actor,ref['resource_version_id'],'content.read')
            if source['course_id']!=r['course_id'] or source['content_hash']!=ref['content_hash']:
                fail('SOURCE_MISMATCH',409,'来源资料版本与题目记录不一致')
            source_content=source['content'] or {}
            source_materials.append({'resource_id':source['resource_id'],'resource_version_id':source['id'],
                                     'version':source['version'],'title':source_content.get('title') or source['title'],
                                     'locator':ref['locator'],'content_hash':source['content_hash'],
                                     'body_text':source_content.get('body_text','')})
        result['source_materials']=source_materials
        if selected['source_manifest'].get('artifact_sha256'):
            result['candidate_history'] = [
                {'version': v['version'], 'content': v['content'],
                 'grading_notes': (v['restricted_content'] or {}).get('grading_notes', '')}
                for v in versions if v['id'] != selected['id']
            ]
    return clean(result)


async def get_course(db,actor,course_id):
    c=await course_row(db,actor,course_id)
    ids=await allowed_class_ids(db,actor,course_id)
    groups=await rows(db,'SELECT id,name FROM public.usergroup WHERE org_id=:org ORDER BY id',org=actor.org_id)
    groups=[g for g in groups if g['id'] in ids]
    for g in groups:
        if actor.role=='teacher':
            members=await rows(db,'SELECT u.id user_id,u.username display_name FROM public.usergroupuser m JOIN public."user" u ON u.id=m.user_id JOIN ea.principal p ON p.user_id=u.id AND p.org_id=m.org_id WHERE m.org_id=:org AND m.usergroup_id=:grp AND p.disabled_at IS NULL AND (m.expires_at IS NULL OR m.expires_at>now()) ORDER BY u.id',org=actor.org_id,grp=g['id'])
            visible=[]
            for m in members:
                try:await require_course(db,actor,course_id,student_id=m['user_id'],class_id=g['id'])
                except HTTPException:continue
                visible.append(m)
            g['members']=visible
        else:g['members']=[]
    resources=[]
    for r in await rows(db,'SELECT id FROM ea.resource WHERE course_id=:course AND org_id=:org AND archived_at IS NULL ORDER BY created_at DESC',course=course_id,org=actor.org_id):
        try:resources.append((await get_resource(db,actor,r['id']))['version'])
        except HTTPException as e:
            if e.status_code==403:continue
            raise
    policy=await one(db,"SELECT id,rules FROM ea.policy_version WHERE course_id=:course AND org_id=:org ORDER BY version DESC,created_at DESC LIMIT 1",course=course_id,org=actor.org_id)
    bindings=(await list_bindings(db,actor,course_id))['items']
    summary = await course_summary(db,actor,c)
    prof_status = 'unconfigured'
    prof_reason = '研究画像未执行，当前展示有效成绩统计'
    if profiling_env_file() and not profiling_fixture_enabled(course_id):
        prof_status = 'configured_unverified'
        prof_reason = '已配置在线研究画像模型，可对受支持 Java 作答生成研究画像'
    elif profiling_fixture_enabled(course_id):
        prof_status = 'verified'
        prof_reason = '已启用在线研究画像联调（合成响应），支持 Java 代码作答分析、增量版本与改分重建'
    capabilities = [
        {'key':'course_qa','status':'unconfigured','reason':'尚未配置模型，资料阅读与笔记可用'},
        {'key':'research_profile','status':prof_status,'reason':prof_reason},
    ]
    if actor.role=='teacher' and 'content.generate' in summary['allowed_actions'] and os.getenv('EA_GENERATION_FIXTURE_COURSE_ID') == str(course_id):
        capabilities.append({'key':'generation_fixture','status':'available','reason':'合成 Java 出题联调'})
    if actor.role=='teacher' and 'content.generate' in summary['allowed_actions'] and generation_env_file() and policy:
        rules = policy_rules(policy)
        if 'research_generator' in rules['allowed_generation_modes'] and rules['maximum_task_budget'] > 0:
            catalog = Path(__file__).resolve().parents[8] / 'config/java-basics.json'
            codes = list(json.loads(catalog.read_text(encoding='utf-8'))['concepts'])
            capabilities.append({'key':'generation_execute','status':'available','reason':'模型出题',
                                 'concept_codes':codes,'maximum_task_budget':rules['maximum_task_budget']})
    # 布置作业时沿用课程的成绩复核策略，提交时仍由服务端复核。
    allow_review = bool(policy and policy_rules(policy)['allow_review'])
    from src.education.practice_templates import template_code
    catalog = await course_knowledge_points(db, actor.org_id, course_id)
    points = [{key: point[key] for key in ('id', 'code', 'label', 'version')} |
              {'practice_template_code': template_code(point)} for point in catalog.canonical_kps]
    return clean({'allow_review':allow_review,'course':summary,'description':c['description'] or '', 'learnings':c['learnings'] or '', 'chapters':[],'classes':groups,'resources':resources,'bindings':bindings,'policy_version_id':policy['id'] if policy else None,'knowledge_points':points,'capabilities':capabilities,'etag':course_etag(c)})


def binding_settings(content, data):
    plan = content.get('assessment') or {}
    exam = plan.get('kind') == 'exam'
    minutes = plan.get('duration_minutes', 0)
    if exam and (data['max_attempts'] != 1 or data['answer_release'] != 'after_due'):
        fail('INVALID_EXAM_RULES', 422, '考试仅允许一次作答，答案统一在截止后开放')
    return {'duration_minutes': (minutes or 90) if exam else minutes,
            'answer_release': data['answer_release'], 'exam': exam}


def attempt_deadline(binding, attempt):
    minutes = binding['rules_snapshot'].get('duration_minutes', 0)
    if minutes:
        return min(attempt['grant_end'] or binding['due_at'],
                   attempt['created_at'] + timedelta(minutes=minutes))


def check_deadline(deadline, now):
    if deadline and now >= deadline:
        fail('ATTEMPT_EXPIRED', 409, '本次作答时间已到，不能继续保存或提交')


async def binding_row(db,actor,binding_id,action=None):
    b=must(await one(db,f"""SELECT ab.*, {BINDING_TITLE_SQL} AS title,
        COALESCE(NULLIF(ab.rules_snapshot->>'description','真实 API 验收创建；仅含合成演示数据。'),a.description) AS description,
        r.criteria,r.maximum_score,v.content,v.restricted_content,clock_timestamp() AS checked_at
        FROM ea.assignment_binding ab JOIN public.assignment a ON a.id=ab.assignment_id
        JOIN ea.rubric_version r ON r.id=ab.rubric_version_id JOIN ea.resource_version v ON v.id=ab.resource_version_id
        WHERE ab.id=:id AND ab.org_id=:org""",id=binding_id,org=actor.org_id))
    await require_course(db,actor,b['course_id'],action=action,class_id=b['usergroup_id'],student_id=actor.user_id if actor.role=='student' else None)
    if actor.role=='student':
        rec=await one(db,'SELECT id FROM ea.assignment_recipient WHERE binding_id=:b AND student_id=:u',b=binding_id,u=actor.user_id)
        if not rec:fail('SCOPE_DENIED',403,'此作业未布置给你')
    return personal.project(b, b['rules_snapshot'].get('personal_practice'))


def binding_etag(b):return etag(digest({'id':b['id'],'state':b['status'],'time':b['state_changed_at']})[:24])


async def list_bindings(db,actor,course_id):
    await course_row(db,actor,course_id)
    items=[]
    # Avoid loading and projecting other students' private exercises on a course visit.
    query = "SELECT ab.id FROM ea.assignment_binding ab WHERE ab.org_id=:org AND ab.course_id=:course"
    params = dict(org=actor.org_id, course=course_id)
    if actor.role == 'student':
        query += " AND EXISTS (SELECT 1 FROM ea.assignment_recipient rec WHERE rec.binding_id=ab.id AND rec.student_id=:student)"
        params['student'] = actor.user_id
    for b in await rows(db, query + ' ORDER BY ab.created_at DESC', **params):
        try:view=await get_binding(db,actor,b['id'])
        except HTTPException as e:
            if e.status_code==403:continue
            raise
        items.append(view)
    return {'items':items,'page':{'has_more':False,'next_cursor':None}}


async def get_binding(db,actor,binding_id):
    b=await binding_row(db,actor,binding_id)
    result={k:b[k] for k in ['id','assignment_id','org_id','course_id','version','title','description','resource_version_id','rubric_version_id','policy_version_id','publication_event_id','usergroup_id','opens_at','due_at','max_attempts','answer_release','allow_review','status']}
    settings=b['rules_snapshot']
    if settings.get('personal_practice'):
        result['personal_practice'] = True
    result['duration_minutes']=settings.get('duration_minutes',0)
    result['answer_release']=settings.get('answer_release',b['answer_release'])
    result.update(binding_id=b['id'],recipient=None,own_submission_ids=[],grading_criteria=b['criteria'],maximum_score=b['maximum_score'],question_content=visible_content(b['content'],actor),etag=binding_etag(b))
    if actor.role=='student':
        rec=must(await one(db,'SELECT id,binding_id,student_id,usergroup_id FROM ea.assignment_recipient WHERE binding_id=:id AND student_id=:u',id=binding_id,u=actor.user_id))
        rec['active_grants']=await rows(db,'SELECT id,grant_kind,starts_at,expires_at,allowed_attempts FROM ea.resubmission_grant WHERE recipient_id=:id AND revoked_at IS NULL AND starts_at<=now() AND expires_at>now()',id=rec['id'])
        rec['attempts']=await rows(db,"""SELECT a.id,a.attempt_no,a.status,a.draft_revision,
            a.created_at,g.expires_at grant_end FROM ea.attempt a
            LEFT JOIN ea.resubmission_grant g ON g.id=a.resubmission_grant_id
            WHERE a.recipient_id=:id ORDER BY a.attempt_no""",id=rec['id'])
        for attempt in rec['attempts']:
            deadline=attempt_deadline(b,attempt)
            if deadline:attempt['expires_at']=deadline
            del attempt['created_at'],attempt['grant_end']
        result['recipient']=rec
        # A withdrawn publication cannot reveal new assignment content. Existing
        # attempts retain their immutable question snapshot for historical use.
        if not rec['attempts']:
            try:await resource_version(db,actor,b['resource_version_id'])
            except HTTPException as exc:
                if exc.status_code!=403:raise
                result['question_content']={}
                result['content_access']='withdrawn'
        if settings.get('personal_practice'):
            try:
                await personal.assert_available(db,b,actor)
            except HTTPException as exc:
                if exc.status_code != 409: raise
                result.update(question_content={}, content_access='withdrawn', status='paused')
        if settings.get('exam') or b['content'].get('assessment', {}).get('kind') == 'exam':
            publication = await one(db, """SELECT id,action FROM ea.publication_event
                WHERE org_id=:org AND course_id=:course AND resource_version_id=:version AND usergroup_id=:group_id
                ORDER BY event_no DESC LIMIT 1""", org=actor.org_id, course=b['course_id'],
                version=b['resource_version_id'], group_id=b['usergroup_id'])
            if (not publication or publication['action'] != 'publish'
                    or publication['id'] != b['publication_event_id'] or b['status'] != 'assigned'):
                result['question_content'] = {}
                result['content_access'] = 'withdrawn'
        sub=await rows(db,'SELECT s.id FROM ea.submission s JOIN ea.attempt a ON a.id=s.attempt_id WHERE a.binding_id=:b AND s.student_id=:u ORDER BY accepted_at',b=binding_id,u=actor.user_id)
        result['own_submission_ids']=[s['id'] for s in sub]
        if result.get('content_access')=='withdrawn':pass
        elif result['answer_release']=='after_due' and b['checked_at']>=b['due_at']:
            result['answer_key']=b['restricted_content']
        elif result['answer_release']=='after_submit' and sub:
            result['answer_key']=b['restricted_content']
        elif result['answer_release']=='after_effective' and sub:
            effective=await one(db,'SELECT g.id FROM ea.grade_revision g JOIN ea.submission s ON s.id=g.submission_id JOIN ea.attempt a ON a.id=s.attempt_id WHERE a.binding_id=:b AND s.student_id=:u LIMIT 1',b=binding_id,u=actor.user_id)
            if effective:result['answer_key']=b['restricted_content']
        if result.get('answer_key'):
            result['question_content']=visible_content(b['content'],actor,attempted=True)
            result['answer_key'] = {'answers': result['answer_key'].get('answers', []), 'grading_notes': ''}
    elif actor.role=='teacher':
        await require_course(db,actor,b['course_id'],action='task.manage',class_id=b['usergroup_id'])
        result['recipients']=await rows(db,'SELECT r.id,r.binding_id,r.student_id,r.usergroup_id,u.username display_name FROM ea.assignment_recipient r JOIN public."user" u ON u.id=r.student_id WHERE r.binding_id=:b ORDER BY r.student_id',b=binding_id)
        result['answer_key']=b['restricted_content']
    return clean(result)


async def attempt_row(db,actor,attempt_id,lock=False):
    a=must(await one(db,"""SELECT a.*,g.expires_at grant_end FROM ea.attempt a
        LEFT JOIN ea.resubmission_grant g ON g.id=a.resubmission_grant_id
        WHERE a.id=:id AND a.org_id=:org"""+(' FOR UPDATE OF a' if lock else ''),id=attempt_id,org=actor.org_id))
    if actor.role!='student' or a['student_id']!=actor.user_id:fail('SCOPE_DENIED',403,'草稿仅本人可见')
    binding=await binding_row(db,actor,a['binding_id'])
    if binding['rules_snapshot'].get('personal_practice'):
        a['personal_practice'] = binding['rules_snapshot']['personal_practice']
        if a['status'] == 'draft':
            await personal.assert_available(db,binding,actor,lock=lock)
    a['expires_at']=attempt_deadline(binding,a)
    if a['status'] in ('draft','abandoned'):
        check_deadline(a['expires_at'],binding['checked_at'])
    return a


async def get_attempt(db,actor,attempt_id):
    a=await attempt_row(db,actor,attempt_id)
    v=must(await one(db,'SELECT content FROM ea.resource_version WHERE id=:id',id=a['resource_version_id']))
    result={k:a[k] for k in ['id','binding_id','recipient_id','student_id','attempt_no','resource_version_id','rubric_version_id','status','draft','draft_revision','resubmission_grant_id','updated_at']}
    if a.get('personal_practice'):
        v = personal.project(v, a['personal_practice'])
        result['personal_practice'] = True
    if a['expires_at']:result['expires_at']=a['expires_at']
    result.update(question_content=visible_content(v['content'],actor,attempted=True),draft_hash=digest(a['draft']),etag=etag(a['draft_revision']))
    return clean(result)


async def submission_row(db,actor,submission_id,action=None,lock=False):
    s=must(await one(db,'SELECT s.*,a.binding_id,a.recipient_id,a.resource_version_id,a.rubric_version_id,b.usergroup_id,b.policy_version_id,b.allow_review,b.rules_snapshot FROM ea.submission s JOIN ea.attempt a ON a.id=s.attempt_id JOIN ea.assignment_binding b ON b.id=a.binding_id WHERE s.id=:id AND s.org_id=:org'+(' FOR UPDATE OF s' if lock else ''),id=submission_id,org=actor.org_id))
    if actor.role=='student' and s['student_id']!=actor.user_id:fail('SCOPE_DENIED',403,'只能访问本人的作答')
    await require_course(db,actor,s['course_id'],action=action or ('submission.grade' if actor.role=='teacher' else None),student_id=s['student_id'],class_id=s['usergroup_id'])
    return s


async def grades(db,submission_id):
    return await rows(db,"SELECT g.*,e.score,e.maximum_score,e.source judgment_source,e.feedback,e.details->'item_scores' item_scores FROM ea.grade_revision g JOIN ea.evaluation e ON e.id=g.evaluation_id WHERE g.submission_id=:id ORDER BY g.revision DESC",id=submission_id)


async def review_view(db,review_id):
    row=must(await one(db,'SELECT id,submission_id,grade_revision_id,request_text,status,resolved_revision_id,resolution,resolved_at,created_at FROM ea.review_request WHERE id=:id',id=review_id))
    revision=must(await one(db,'SELECT max(revision) revision FROM ea.grade_revision WHERE submission_id=:id',id=row['submission_id']))
    row['etag']=etag(revision['revision'])
    return clean(row)


async def record_draft_edits(db, actor, a, draft):
    def values(document):
        return {x['item_id']: x['value'] for x in (document or {}).get('answers', [])}
    old, new = values(a['draft']), values(draft)
    changed = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
    await execute(db, """INSERT INTO ea.audit_event
        (org_id,course_id,actor_id,action,target_type,target_id,request_id,reason_code,metadata)
        VALUES(:org,:course,:actor,'assessment.draft','attempt',:id,:request,'USER_COMMAND',CAST(:payload AS jsonb))""",
        org=actor.org_id, course=a['course_id'], actor=actor.principal_id, id=str(a['id']),
        request=str(uuid4()), payload=canonical(dict(revision=a['draft_revision']+1, changed_items=changed)))


async def teacher_evidence(db, actor, s, questions):
    attempt = must(await one(db, 'SELECT attempt_no FROM ea.attempt WHERE id=:id', id=s['attempt_id']))
    edits = await rows(db, """SELECT metadata->'revision' revision, metadata->'changed_items' changed_items,
        created_at AS at FROM ea.audit_event WHERE org_id=:org AND course_id=:course
        AND action='assessment.draft' AND target_type='attempt' AND target_id=:id ORDER BY id""",
        org=actor.org_id, course=s['course_id'], id=str(s['attempt_id']))
    key = must(await one(db, 'SELECT restricted_content FROM ea.resource_version WHERE id=:id', id=s['resource_version_id']))
    expected = {x['item_id']:x['value'] for x in (key['restricted_content'] or {}).get('answers', [])}
    answers = {x['item_id']:x['value'] for x in s['answer_snapshot']['answers']}
    items = []
    for q in questions:
        k = q['item_id']
        item = dict(item_id=k, type=q['type'], knowledge_point_ids=q.get('knowledge_point_ids', []),
                    selected=answers.get(k), rubric=q.get('rubric'))
        if q['type'] in ('single_choice','boolean') and k in expected:
            item['correct'] = answers.get(k) == expected[k]
            if not item['correct'] and q['type']=='single_choice':
                item['wrong_option'] = answers.get(k)
        items.append(item)
    return dict(attempt_no=attempt['attempt_no'], submitted_at=s['accepted_at'], edits=edits, items=items)


async def get_submission(db,actor,submission_id):
    s=await submission_row(db,actor,submission_id)
    history=await grades(db,submission_id);current=history[0] if history else None
    receipt={k:s[k] for k in ['attempt_id','receipt_id','student_id','accepted_at','provenance']};receipt.update(submission_id=s['id'],evaluation_state='effective' if current else 'needs_teacher',etag=etag(current['revision'] if current else 0))
    v=await one(db,'SELECT content FROM ea.resource_version WHERE id=:id',id=s['resource_version_id'])
    practice = (s.get('rules_snapshot') or {}).get('personal_practice')
    v = personal.project(v, practice)
    result={'receipt':receipt,'binding_id':s['binding_id'],'course_id':s['course_id'],'recipient_id':s['recipient_id'],'answer_snapshot':s['answer_snapshot'],'question_content':visible_content(v['content'],actor,attempted=True),'resource_version_id':s['resource_version_id'],'rubric_version_id':s['rubric_version_id'],'effective_grade':current,'grade_history':history,'reviews':await rows(db,'SELECT id,grade_revision_id,request_text,status,resolution,resolved_revision_id,created_at FROM ea.review_request WHERE submission_id=:id ORDER BY created_at DESC',id=submission_id),'pipeline':{'evaluation':'effective' if current else 'needs_teacher','profile':'ready' if current else 'not_connected','recommendation':'ready' if current else 'not_connected'},'etag':receipt['etag']}
    if practice: result['personal_practice'] = True
    if actor.role=='teacher':
        result['teacher_evidence'] = await teacher_evidence(db, actor, s, v['content'].get('questions', []))
        result['candidate_evaluations']=await rows(db,"SELECT id,submission_id,source,outcome,score,maximum_score,details->'item_scores' item_scores,feedback->>'text' feedback,producer_version,created_at FROM ea.evaluation WHERE submission_id=:id ORDER BY created_at DESC",id=submission_id)
    result['reviews']=[await review_view(db,r['id']) for r in result['reviews']]
    if current:
        rec=await one(db,'SELECT state FROM ea.recommendation_version WHERE org_id=:org AND course_id=:course AND student_id=:student ORDER BY created_at DESC LIMIT 1',org=actor.org_id,course=s['course_id'],student=s['student_id'])
        result['pipeline']['recommendation']=rec['state'] if rec else 'not_connected'
    return clean(result)


async def course_knowledge_points(db, org, course):
    """One scoped ID/code map. Snapshot aliases are search terms, never new evidence."""
    integ = str(_integration_dir())
    if integ not in sys.path:
        sys.path.append(integ)
    from knowledge_point_resolver import resolve_course_knowledge_points

    points = await rows(db, """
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
        SELECT p.id,p.code,p.label,p.version,p.definition,coalesce(n.aliases, '[]'::jsonb) AS textbook_aliases
        FROM ea.knowledge_point p LEFT JOIN names n ON n.kp=p.id::text
        WHERE p.org_id=:org AND p.course_id=:course ORDER BY p.code,p.version""",
        org=org, course=course)
    return resolve_course_knowledge_points(points)


async def learning_state(db,actor,course_id,student_id):
    await course_row(db,actor,course_id,action='profile.read' if actor.role=='teacher' else None,student_id=student_id)
    if actor.role=='student' and student_id!=actor.user_id:fail('SCOPE_DENIED',403)
    p=await one(db,'SELECT * FROM ea.profile_version WHERE org_id=:org AND course_id=:course AND student_id=:student ORDER BY version DESC LIMIT 1',org=actor.org_id,course=course_id,student=student_id)
    evidence=[]
    if p and actor.role=='teacher':
        ids=[e['evidence_id'] for e in p['evidence_manifest']]
        for eid in ids:
            evidence.append(await one(db,'SELECT id,knowledge_point_id,source_type,provenance,judgment_source,summary,observed_at,grade_revision_id FROM ea.evidence_event WHERE id=:id AND org_id=:org AND student_id=:student AND course_id=:course',id=eid,org=actor.org_id,student=student_id,course=course_id))
    access='allowed'
    if actor.role=='teacher':
        try:await require_course(db,actor,course_id,action='evidence.read',student_id=student_id)
        except HTTPException as exc:
            if exc.status_code!=403:raise
            access='restricted'
    self_reports=[]
    evidence = [e for e in evidence if e and (access == 'allowed' or e.get('judgment_source') != 'self_report')]
    for item in evidence:
        summary = item['summary']
        if item.get('source_type') == 'observation' and item.get('judgment_source') == 'self_report':
            emo = summary.get('emotion_label') or summary.get('emotion_state') or '未指定'
            goal = summary.get('learning_goal_label') or summary.get('learning_goal') or '未指定'
            if access == 'allowed':
                note_part = f" · 自述：{summary['note_text']}" if summary.get('note_text') else ''
                item['summary_text'] = f"学生主动反馈 · 情绪[{emo}] · 动机[{goal}]{note_part}"
                self_reports.append({
                    'evidence_id': str(item['id']),
                    'knowledge_point_id': str(item['knowledge_point_id']),
                    'observed_at': item['observed_at'],
                    **summary,
                })
            item['content_access'] = access
            continue
        if access == 'allowed':
            for key in ('submission_id', 'problem_title'):
                if summary.get(key):
                    item[key] = summary[key]
        text = f"作业总分 {summary.get('score', '—')} / {summary.get('maximum_score', '—')}"
        if access == 'allowed' and summary.get('item_scores'):
            items = []
            for score in summary['item_scores']:
                shared = '（多知识点共同考查）' if score['knowledge_point_count'] > 1 else ''
                items.append(f"{score['item_id']} {score['score']} / {score['maximum_score']}{shared}")
            text += '，关联题目 ' + '、'.join(items)
        elif access != 'allowed':
            item['summary'] = {key: value for key, value in summary.items() if key in ('score','maximum_score','kind','mastery')}
        item['summary_text'] = text
        item['content_access'] = access
    stats=await rows(db,"""SELECT g.id, e.score,e.maximum_score,e.source,
            s.id AS submission_id,s.accepted_at AS submitted_at,s.provenance,
            e.details->'item_scores' AS outcome_scores,
            ab.rules_snapshot->'personal_practice' AS personal_practice
        FROM ea.grade_revision g JOIN ea.evaluation e ON e.id=g.evaluation_id
        JOIN ea.submission s ON s.id=g.submission_id
        JOIN ea.attempt t ON t.id=s.attempt_id
        JOIN ea.assignment_binding ab ON ab.id=t.binding_id
        WHERE g.org_id=:org AND g.course_id=:course AND g.student_id=:student
          AND NOT EXISTS (SELECT 1 FROM ea.grade_revision next WHERE next.supersedes_id=g.id)
        ORDER BY s.accepted_at DESC,s.id DESC""",org=actor.org_id,course=course_id,student=student_id)
    pending_raw = await rows(db,"""SELECT s.id AS submission_id, s.accepted_at AS submitted_at, ab.usergroup_id,
            ab.rules_snapshot->'personal_practice' AS personal_practice,
            COALESCE(NULLIF(trim(a.title),''), v.content->>'title', '课程作业') AS title
        FROM ea.submission s
        JOIN ea.attempt t ON t.id=s.attempt_id
        JOIN ea.assignment_binding ab ON ab.id=t.binding_id
        JOIN public.assignment a ON a.id=ab.assignment_id
        JOIN ea.resource_version v ON v.id=t.resource_version_id
        WHERE s.org_id=:org AND s.course_id=:course AND s.student_id=:student
          AND NOT EXISTS (SELECT 1 FROM ea.grade_revision g WHERE g.submission_id=s.id)
        ORDER BY s.accepted_at DESC,s.id DESC""",org=actor.org_id,course=course_id,student=student_id)
    resolved_kps = await course_knowledge_points(db, actor.org_id, course_id)
    from knowledge_point_resolver import normalize_states_with_resolved_kps
    states = p['states'] if p else {}
    can_read = actor.role == 'teacher' and access == 'allowed'
    fields = (p.get('research_fields') or {}) if p else {}
    dims_raw = copy.deepcopy((fields.get('profile_dimensions') or {}).get('items', {})) if isinstance(fields.get('profile_dimensions'), dict) else {}
    mode = fields.get('profiling_mode', {}).get('mode', 'statistics')
    progress = []
    trace = None
    if actor.role == 'teacher' and p:
        from src.education.learning_progress import learning_progress, visible_grade_ids
        allowed_grades = await visible_grade_ids(db, actor, course_id, student_id) if can_read else set()
        progress = await learning_progress(db, actor, course_id, student_id) if allowed_grades else []
        evidence = [e for e in evidence if e and (e.get('source_type') == 'observation' or str(e.get('grade_revision_id')) in allowed_grades)]
        stats = [s for s in stats if str(s['id']) in allowed_grades]
        can_read = can_read and len(evidence) == len(p['evidence_manifest']) and bool(allowed_grades)
        if not can_read:
            states = {}
            evidence = [e for e in evidence if e.get('judgment_source') != 'self_report']
        elif mode in ('fixture', 'model'):
            from src.education.recommendation_import import teacher_trace
            trace = await teacher_trace(db, actor, p, {str(e['id']) for e in evidence})
    if actor.role == 'teacher' and pending_raw:
        # A course-level grant may cover only one of this student's classes.
        permitted = set()
        if can_read:
            for group in {row['usergroup_id'] for row in pending_raw}:
                try:
                    for action in ('profile.read', 'evidence.read'):
                        await require_course(db, actor, course_id, action=action,
                                             student_id=student_id, class_id=group)
                except HTTPException as exc:
                    if exc.status_code != 403:
                        raise
                else:
                    permitted.add(group)
        pending_raw = [row for row in pending_raw if row['usergroup_id'] in permitted]
    if can_read and p and resolved_kps.canonical_kps:
        # 动态规范化：支持正式知识点改名、别名合并历史保留，并将未作答新知识点保留为 unknown
        states = normalize_states_with_resolved_kps(states, resolved_kps, include_unattempted=True)
        if dims_raw and isinstance(dims_raw.get('knowledge_mastery'), dict):
            km_concepts = dict(dims_raw['knowledge_mastery'].get('concepts') or {})
            remapped_km = {}
            for raw_code, info in km_concepts.items():
                if not isinstance(info, dict):
                    continue
                c_code = resolved_kps.resolve_code(raw_code)
                if not c_code:
                    continue
                c_id = resolved_kps.canonical_code_to_id.get(c_code) or info.get('knowledge_point_id')
                c_label = resolved_kps.canonical_labels.get(c_code) or info.get('label') or c_code
                if c_code not in remapped_km:
                    remapped_km[c_code] = {**info, 'knowledge_point_id': c_id, 'label': c_label}
                else:
                    prev_c = remapped_km[c_code]
                    merged_counts = dict(prev_c.get('counts') or {})
                    for k_cnt, v_cnt in (info.get('counts') or {}).items():
                        merged_counts[k_cnt] = int(merged_counts.get(k_cnt, 0)) + int(v_cnt)
                    prev_c['counts'] = merged_counts
                    prev_c['evidence_ids'] = list(dict.fromkeys(list(prev_c.get('evidence_ids') or []) + list(info.get('evidence_ids') or [])))
            for kp_meta in resolved_kps.canonical_kps:
                if kp_meta['code'] not in remapped_km:
                    remapped_km[kp_meta['code']] = {
                        'knowledge_point_id': kp_meta['id'],
                        'label': kp_meta['label'],
                        'state': 'unknown',
                        'mastery_tier': 'unknown',
                        'counts': {'Good': 0, 'Bad': 0, 'Unknown': 0}, 'by_question_type': {},
                        'evaluation': '该知识点暂无有效评分，掌握情况保留为未知。',
                        'evidence_ids': [],
                    }
            dims_raw['knowledge_mastery']['concepts'] = remapped_km
        if dims_raw and isinstance(dims_raw.get('learning_behavior'), dict) and pending_raw:
            lb = dims_raw['learning_behavior']
            lb['pending_grading_count'] = len(pending_raw)
            if '待批阅' not in str(lb.get('summary_text') or ''):
                lb['summary_text'] = str(lb.get('summary_text') or '').rstrip('。') + f"，另有 {len(pending_raw)} 份已提交待批阅（不按 0 分计）。"
    if not can_read:
        if p and resolved_kps.canonical_kps:
            states = normalize_states_with_resolved_kps(states, resolved_kps, include_unattempted=False)
        states = {key: {'state': point.get('state', 'unknown'), 'evidence_ids': [],
                        'reason': '根据本课程的学习记录更新。'} for key, point in states.items()}
    pending_practices = [row for row in pending_raw if row.get('personal_practice')]
    outcomes = []
    if p and (can_read or actor.role == 'student') and (any(g.get('personal_practice') for g in stats) or pending_practices):
        from src.education.practice_outcome import practice_outcomes
        outcomes = practice_outcomes(
            stats, p, teacher=can_read,
            pending_practices=pending_practices,
            kp_id_map=resolved_kps.id_to_canonical_id,
            kp_code_map=resolved_kps.code_to_canonical_code,
        )
    pending_views = [
        {
            'submission_id': str(row['submission_id']),
            'title': str(row.get('title') or '课程作业'),
            'submitted_at': row['submitted_at'],
            'personal_practice': bool(row.get('personal_practice')),
            'status': 'pending_grading',
        }
        for row in pending_raw
    ] if (can_read or actor.role == 'student') else []
    kp_catalog_view = [
        {'id': kp['id'], 'code': kp['code'], 'label': kp['label'], 'aliases': kp['aliases']}
        for kp in resolved_kps.canonical_kps
    ] if (can_read or actor.role == 'student') else []
    student_overview = {}
    if actor.role == 'student' and dims_raw:
        aff_node = dims_raw.get('affect_and_motivation') or {}
        latest_sr = aff_node.get('latest_self_report') if isinstance(aff_node, dict) else None
        student_overview = {
            'knowledge_mastery_summary': (dims_raw.get('knowledge_mastery') or {}).get('summary_text', ''),
            'error_patterns_summary': (dims_raw.get('error_patterns') or {}).get('summary_text', ''),
            'learning_behavior_summary': (dims_raw.get('learning_behavior') or {}).get('summary_text', ''),
            'short_term_summary': (dims_raw.get('short_term_state') or {}).get('summary_text', ''),
            'long_term_summary': (dims_raw.get('long_term_performance') or {}).get('summary_text', ''),
            'version_diff_summary': (dims_raw.get('long_term_performance') or {}).get('version_diff_summary', ''),
            'overall_trend': (dims_raw.get('long_term_performance') or {}).get('overall_trend', ''),
            'affect_and_motivation': {
                'status': aff_node.get('status', 'unknown') if isinstance(aff_node, dict) else 'unknown',
                'summary_text': aff_node.get('summary_text', '') if isinstance(aff_node, dict) else '',
                'latest_emotion_label': latest_sr.get('emotion_label') if isinstance(latest_sr, dict) else None,
                'latest_learning_goal_label': latest_sr.get('learning_goal_label') if isinstance(latest_sr, dict) else None,
                'observed_at': latest_sr.get('observed_at') if isinstance(latest_sr, dict) else None,
            },
        }
    return clean({'course_id':course_id,'student_id':student_id,'profile_version_id':p['id'] if p else None,
        'version':p['version'] if p else 0, 'method_kind':p['method_kind'] if p else None,
        'previous_version_id':p['previous_version_id'] if p and can_read else None,
        'capability_status':p['capability_status'] if p else 'not_connected',
        'runtime_capability_status':'verified' if mode in ('fixture','model') else 'unconfigured',
        'profiling_mode':mode, 'learning_progress':progress, 'practice_outcomes':outcomes,
        **({'pending_submissions': pending_views} if pending_views else {}),
        **({'knowledge_point_catalog': kp_catalog_view} if kp_catalog_view else {}),
        **({'recommendation_trace': trace} if trace else {}),
        'exposed_issues':fields.get('exposed_issues',{}).get('items',[]) if can_read else [],
        'concept_summaries':fields.get('concept_summaries',{}).get('items',{}) if can_read else {},
        'observations':fields.get('observations',{}).get('items',[]) if can_read else [],
        'profile_dimensions':dims_raw if can_read else {},
        **({'student_profile_overview': student_overview} if student_overview else {}),
        'self_reports':self_reports if can_read else [],
        'update_status':'ready' if p else 'not_started','states':states,'research_fields':{},'evidence':evidence,'statistics':{'effective_results':len(stats),'score_sum':sum(float(s['score']) for s in stats),'maximum_sum':sum(float(s['maximum_score']) for s in stats),'description':'有效成绩的确定性统计，不是知识掌握概率'},'research_status':'current' if mode in ('fixture','model') else 'stale' if p and p['trigger_type']=='grade_corrected' else 'not_connected','etag':etag(p['version'] if p else 0),'trigger_type':p['trigger_type'] if p else None,'trigger_event_key':p['trigger_event_key'] if p and can_read else None,'trigger_grade_id':p['trigger_grade_id'] if p and can_read else None})


async def recommendations(db,actor,course_id,student_id):
    state=await learning_state(db,actor,course_id,student_id)
    r=await one(db,"""SELECT * FROM ea.recommendation_version
        WHERE org_id=:org AND course_id=:course AND student_id=:student
        AND profile_version_id=:profile AND method_version='course-deadline-rule-v1'
        ORDER BY created_at DESC LIMIT 1""",org=actor.org_id,course=course_id,
        student=student_id,profile=state['profile_version_id'])
    items=[]
    if r:
        # 课程规则回退也不能把试卷作为日常练习。
        for item in await rows(db, """SELECT i.id,i.rank,i.knowledge_point_id,i.resource_version_id,
                       i.binding_id,i.recipient_id,i.reason,i.evidence_id,b.assignment_id,a.title
                FROM ea.recommendation_item i
                LEFT JOIN ea.assignment_binding b ON b.id=i.binding_id
                LEFT JOIN public.assignment a ON a.id=b.assignment_id
                JOIN ea.resource_version v ON v.id=COALESCE(b.resource_version_id,i.resource_version_id)
                WHERE recommendation_version_id=:id
                  AND b.rules_snapshot->'personal_practice' IS NULL
                  AND (v.content->'assessment'->>'kind') IS DISTINCT FROM 'exam'
                  AND (v.source_manifest->'assessment'->>'kind') IS DISTINCT FROM 'exam'
                  AND COALESCE(v.source_manifest->>'resource_kind','exercise')='exercise'
                  AND COALESCE(v.source_manifest->>'resource_purpose','practice')='practice'
                  AND COALESCE(v.content->>'resource_purpose','practice')='practice'
                  AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v.content->'questions') q
                                  WHERE COALESCE(q->>'resource_purpose','practice')<>'practice')
                ORDER BY rank""",id=r['id']):
            if item['binding_id']:
                b=await binding_row(db,actor,item['binding_id'])
                if b['status']!='assigned' or (b.get('content') or {}).get('assessment',{}).get('kind')=='exam':continue
                current=await one(db,'SELECT action FROM ea.publication_event WHERE resource_version_id=:v AND usergroup_id=:g ORDER BY event_no DESC LIMIT 1',v=b['resource_version_id'],g=b['usergroup_id'])
                if not current or current['action']!='publish':continue
                item['title'] = b['title']
            if actor.role != 'teacher' or not any(
                    str(e['id']) == str(item['evidence_id']) for e in state.get('evidence', [])):
                item.pop('evidence_id', None)
            items.append(item)
    return clean({'id':r['id'] if r else None,'course_id':course_id,'student_id':student_id,'profile_version_id':state['profile_version_id'],'method_version':r['method_version'] if r else None,'strategy':'course_rule' if r else 'none','state':'ready' if items else 'no_content','reason':r['reason'] if r else '完成一次作答并形成有效成绩后生成下一步课程任务建议','items':items,'etag':etag(str(r['id']) if r else '0')})


def item_scores_by_point(questions, details):
    """Index effective item scores by the question's original knowledge-point tags."""
    scores = details.get('item_scores', []) if isinstance(details, dict) else []
    if not isinstance(scores, list):
        return {}
    by_item = {row['item_id']: row.get('score') for row in scores
               if isinstance(row, dict) and isinstance(row.get('item_id'), str)}
    grouped = {}
    for question in questions:
        item_id = question.get('item_id')
        score = by_item.get(item_id)
        maximum = question.get('maximum_score')
        if (type(score) not in (int, float) or type(maximum) not in (int, float)
                or not 0 <= score <= maximum or maximum <= 0):
            continue
        points = list(dict.fromkeys(question.get('knowledge_point_ids', [])))
        item = {'item_id': item_id, 'score': score, 'maximum_score': maximum,
                'knowledge_point_count': len(points)}
        for point in points:
            grouped.setdefault(point, []).append(item)
    return grouped


async def project_grade(db,actor,submission,grade):
    """Append an immutable evidence projection and optionally execute online research profiling in the grade transaction."""
    import sys
    course=submission['course_id'];student=submission['student_id'];org=actor.org_id
    await execute(db,'SELECT pg_advisory_xact_lock(hashtextextended(:key,0))',key=f'profile:{org}:{course}:{student}')

    # 幂等守卫：同一评分事件键已产出画像版本时不再重复追加或调模型
    event_key = 'grade:' + str(grade['id'])
    existing_profile = await one(
        db,
        'SELECT id FROM ea.profile_version WHERE org_id=:org AND course_id=:course AND student_id=:student AND trigger_event_key=:key LIMIT 1',
        org=org,
        course=course,
        student=student,
        key=event_key,
    )
    if existing_profile is not None:
        return

    version=must(await one(db,'SELECT id,resource_id,version,content,restricted_content,source_manifest FROM ea.resource_version WHERE id=:id',id=submission['resource_version_id']))
    binding_meta = await one(db,f"SELECT ab.rubric_version_id, ab.rules_snapshot, {BINDING_TITLE_SQL} title FROM ea.assignment_binding ab JOIN public.assignment a ON a.id=ab.assignment_id JOIN ea.resource_version v ON v.id=ab.resource_version_id WHERE ab.id=:id",id=submission.get('binding_id'))
    version = personal.project(version, ((binding_meta or {}).get('rules_snapshot') or {}).get('personal_practice'))
    problem_title = (binding_meta['title'] if binding_meta else None) or version['content'].get('title') or '混合题型练习'
    kps = list(dict.fromkeys(
        [str(k) for k in version['content'].get('knowledge_point_ids', [])]
        + [str(qk) for q in (version['content'].get('questions') or []) if isinstance(q, dict) for qk in (q.get('knowledge_point_ids') or [])]
    ))
    evaluation=must(await one(db,'SELECT source,score,maximum_score,details,feedback FROM ea.evaluation WHERE id=:id',id=grade['evaluation_id']))
    detailed_scores = item_scores_by_point(version['content'].get('questions', []), evaluation.get('details'))
    for kp in kps:
        await execute(
            db,
            "INSERT INTO ea.evidence_event(org_id,course_id,student_id,knowledge_point_id,grade_revision_id,source_type,provenance,judgment_source,source_event_key,summary,observed_at) VALUES(:org,:course,:student,:kp,:grade,'effective_grade',:prov,:source,:key,CAST(:summary AS jsonb),now()) ON CONFLICT (org_id,source_event_key,knowledge_point_id) DO NOTHING",
            org=org,
            course=course,
            student=student,
            kp=kp,
            grade=grade['id'],
            prov=submission['provenance'],
            source=evaluation['source'],
            key=event_key,
            summary=canonical({
                'score':evaluation['score'],
                'maximum_score':evaluation['maximum_score'],
                'kind':'effective_result',
                **({'item_scores': detailed_scores[kp]} if kp in detailed_scores else {}),
                'mastery':'unknown',
                'submission_id':str(submission['id']),
                'binding_id':str(submission.get('binding_id')) if submission.get('binding_id') else None,
                'problem_title':problem_title,
            }),
        )

    ev=await rows(db,'SELECT e.id,e.knowledge_point_id,e.summary,e.grade_revision_id,e.provenance,e.observed_at,g.submission_id,g.evaluation_id,g.revision,g.reason grade_reason,g.effective_at grade_effective_at FROM ea.evidence_event e JOIN ea.grade_revision g ON g.id=e.grade_revision_id JOIN ea.submission sub ON sub.id=g.submission_id WHERE e.org_id=:org AND e.course_id=:course AND e.student_id=:student AND NOT EXISTS (SELECT 1 FROM ea.grade_revision next WHERE next.supersedes_id=g.id) ORDER BY sub.accepted_at,sub.id,e.id',org=org,course=course,student=student)
    sr_rows=await rows(db,"SELECT id,knowledge_point_id,provenance,summary,observed_at FROM ea.evidence_event WHERE org_id=:org AND course_id=:course AND student_id=:student AND source_type='observation' AND judgment_source='self_report' ORDER BY created_at",org=org,course=course,student=student)
    sr_rows = [sr for sr in sr_rows if sr.get('provenance') == submission['provenance']]
    previous=await one(db,'SELECT id,version,method_kind,research_fields FROM ea.profile_version WHERE org_id=:org AND course_id=:course AND student_id=:student ORDER BY version DESC LIMIT 1 FOR UPDATE',org=org,course=course,student=student)

    # 判断是否启用了在线研究画像（fixture 联调或已配置私有模型 env_file；显式开启 EA_PROFILING_ALLOW_DEMO_MODEL=1 时允许在本地 Demo 课调用真实 DeepSeek）
    fixture_on = profiling_fixture_enabled(course) and submission['provenance'] == 'demo'
    allow_demo_model = os.getenv('EA_PROFILING_ALLOW_DEMO_MODEL') == '1'
    env_file = (
        profiling_env_file()
        if not fixture_on and (submission['provenance'] == 'real' or (allow_demo_model and submission['provenance'] == 'demo'))
        else None
    )
    profile = str(uuid4())
    handoff = None
    research_proj = None
    if (fixture_on or env_file) and ev:
        integ = str(_integration_dir())
        if integ not in sys.path:
            sys.path.append(integ)
        from profiling_runner import (
            freeze_online_projection,
            build_mixed_v2_evidence,
            run_mixed_online_profiling,
        )
        from profiling.mixed_analyzer import BehaviorStats, SelfReportRecord
        resolved = await course_knowledge_points(db, org, course)
        kp_uuid_to_code = resolved.raw_id_to_canonical_code
        code_to_uuid = resolved.canonical_code_to_id
        code_to_label = resolved.canonical_labels

        ev_rows_by_sub = {}
        sub_order = []
        for e_row in ev:
            sid_str = str(e_row['submission_id'])
            if sid_str not in ev_rows_by_sub:
                ev_rows_by_sub[sid_str] = []
                sub_order.append(sid_str)
            ev_rows_by_sub[sid_str].append(e_row)

        mixed_evidences = []
        total_draft_saves = 0
        recent_draft_saves = 0
        grade_corr_count = 0

        for sid_str in sub_order:
            sub_ev_list = ev_rows_by_sub[sid_str]
            first_ev = sub_ev_list[0]
            ev_by_code = {}
            for item_ev in sub_ev_list:
                c_code = kp_uuid_to_code.get(str(item_ev['knowledge_point_id']))
                if c_code and c_code not in ev_by_code:
                    ev_by_code[c_code] = str(item_ev['id'])
            if int(first_ev.get('revision') or 1) > 1:
                grade_corr_count += 1

            if sid_str == str(submission['id']):
                s_row = submission
                rv_row = version
                eval_row = evaluation
                g_row = grade
                title_str = problem_title
                b_id = submission.get('binding_id')
                rub_id = submission.get('rubric_version_id') or (binding_meta.get('rubric_version_id') if binding_meta else None)
            else:
                s_row = await one(db,'SELECT s.*, a.binding_id, a.resource_version_id, a.rubric_version_id, a.attempt_no, a.draft_revision FROM ea.submission s JOIN ea.attempt a ON a.id=s.attempt_id WHERE s.id=:id',id=sid_str)
                rv_row = await one(db,'SELECT id,resource_id,version,content,restricted_content,source_manifest FROM ea.resource_version WHERE id=:id',id=s_row['resource_version_id']) if s_row else None
                eval_row = await one(db,'SELECT source,score,maximum_score,details,feedback FROM ea.evaluation WHERE id=:id',id=first_ev['evaluation_id'])
                g_row = {'id': first_ev['grade_revision_id'], 'revision': first_ev['revision'], 'reason': first_ev.get('grade_reason', ''), 'effective_at': first_ev['grade_effective_at']}
                b_row = await one(db,f"SELECT ab.rubric_version_id, ab.rules_snapshot, {BINDING_TITLE_SQL} title FROM ea.assignment_binding ab JOIN public.assignment a ON a.id=ab.assignment_id JOIN ea.resource_version v ON v.id=ab.resource_version_id WHERE ab.id=:id",id=s_row['binding_id']) if s_row else None
                rv_row = personal.project(rv_row, ((b_row or {}).get('rules_snapshot') or {}).get('personal_practice'))
                title_str = (b_row['title'] if b_row else '') or ''
                b_id = s_row['binding_id'] if s_row else None
                rub_id = (s_row.get('rubric_version_id') if s_row else None) or (b_row.get('rubric_version_id') if b_row else None)

            att_row = None
            if s_row and s_row.get('attempt_id'):
                att_row = await one(db,'SELECT attempt_no,draft_revision FROM ea.attempt WHERE id=:id',id=s_row['attempt_id'])
            rub_row = await one(db,'SELECT criteria FROM ea.rubric_version WHERE id=:id',id=rub_id) if rub_id else None

            d_rev = int((att_row or {}).get('draft_revision') or (s_row or {}).get('draft_revision') or 0)
            total_draft_saves += d_rev
            recent_draft_saves = d_rev

            if s_row and rv_row and eval_row:
                built_ev = build_mixed_v2_evidence(
                    default_evidence_id=str(first_ev['id']),
                    evidence_ids_by_concept=ev_by_code,
                    submission_row=s_row,
                    resource_version_row=rv_row,
                    grade_revision_row=g_row,
                    evaluation_row=eval_row,
                    kp_uuid_to_code=kp_uuid_to_code,
                    kp_id_to_canonical_id=resolved.id_to_canonical_id,
                    rubric_criteria=(rub_row.get('criteria') if isinstance(rub_row, dict) else None),
                    attempt_row=att_row,
                    problem_title=title_str,
                    binding_id=b_id,
                )
                if built_ev is not None:
                    mixed_evidences.append(built_ev)

        mixed_evidences = [row for row in mixed_evidences if row.provenance == submission['provenance']][-5:]
        if mixed_evidences and any(row.submission_id == str(submission['id']) for row in mixed_evidences):
            rev_reqs = await rows(db,'SELECT id FROM ea.review_request WHERE org_id=:org AND course_id=:course AND student_id=:student',org=org,course=course,student=student)
            pending_grade_subs = await rows(db,'SELECT s.id FROM ea.submission s WHERE s.org_id=:org AND s.course_id=:course AND s.student_id=:student AND NOT EXISTS (SELECT 1 FROM ea.grade_revision g WHERE g.submission_id=s.id)',org=org,course=course,student=student)
            used_codes = {code for item in mixed_evidences for q_it in item.items for code in q_it.concept_codes}
            scoped_code_to_uuid = {c: code_to_uuid[c] for c in used_codes if c in code_to_uuid}
            scoped_labels = {c: code_to_label.get(c, c) for c in scoped_code_to_uuid}

            self_report_objs = []
            for sr in sr_rows:
                s_sum = sr.get('summary') or {}
                obs_ts = sr.get('observed_at')
                obs_iso = obs_ts.astimezone(timezone.utc).isoformat() if isinstance(obs_ts, datetime) else str(obs_ts or '')
                self_report_objs.append(SelfReportRecord(
                    evidence_id=str(sr['id']),
                    emotion_state=str(s_sum.get('emotion_state') or 'unspecified'),
                    learning_goal=str(s_sum.get('learning_goal') or 'complete_task'),
                    observed_at=obs_iso,
                    self_perceived_difficulty=s_sum.get('self_perceived_difficulty'),
                    knowledge_point_id=str(sr['knowledge_point_id']),
                    submission_id=s_sum.get('submission_id'),
                    note_text=str(s_sum.get('note_text') or ''),
                ))

            beh_stats = BehaviorStats(
                submission_count=len(mixed_evidences),
                resubmission_or_correction_count=max(0, len(mixed_evidences) - 1),
                total_draft_saves=total_draft_saves,
                recent_draft_saves=recent_draft_saves,
                review_request_count=len(rev_reqs),
                grade_correction_count=grade_corr_count,
                pending_grading_count=len(pending_grade_subs),
                last_submitted_at=mixed_evidences[-1].observed_at,
                evidence_ids=tuple(str(e['id']) for e in ev),
            )
            mode = 'fixture' if fixture_on else 'model'
            prior_rf = (previous.get('research_fields') or {}) if (previous and previous['method_kind'] == 'research_prototype') else None
            prior_mode = (prior_rf or {}).get('profiling_mode', {}).get('mode')
            # Each immutable grade revision has its own cache key. Reuse unaffected
            # submissions, then recompute the timeline from the current grades only.
            rebuild = prior_mode != mode
            try:
                storage_dir = _profiling_storage_dir(org, course, student)
                research_proj = run_mixed_online_profiling(
                    storage_dir,
                    student_id=str(student),
                    course_id=str(course),
                    submissions=mixed_evidences,
                    code_to_uuid=scoped_code_to_uuid,
                    concept_labels=scoped_labels,
                    behavior=beh_stats,
                    self_reports=self_report_objs,
                    env_file=env_file,
                    previous_research_fields=prior_rf if prior_mode == mode else None,
                    force_rebuild=rebuild,
                    provenance=submission['provenance'],
                )
                store = Path(os.getenv('EA_RECOMMENDATION_INPUT_STORE') or storage_dir / 'inputs').expanduser()
                store.mkdir(mode=0o700, parents=True, exist_ok=True)
                handoff, fields = freeze_online_projection(
                    research_proj, ev, scoped_code_to_uuid, store=store, course_id=course, student_id=student,
                    version_id=profile, previous=previous, provenance=submission['provenance'],
                    kp_id_to_canonical_id=resolved.id_to_canonical_id)
            except (OSError, ValueError, KeyError, RuntimeError) as exc:
                import logging
                logging.getLogger(__name__).warning("Projection unavailable (%s)", type(exc).__name__)
                research_proj = None

    task=str(uuid4());manifest=[{'evidence_id':str(e['id'])} for e in ev] + [{'evidence_id':str(sr['id'])} for sr in sr_rows]
    if research_proj is not None:
        states = handoff['ea_states']
        manifest = list(handoff['evidence_manifest']) + [{'evidence_id': str(sr['id'])} for sr in sr_rows]
        method_kind = research_proj.method_kind
        cap_status = research_proj.capability_status
        method_version = research_proj.method_version
        prof_provenance = submission['provenance']
        research_fields_json = canonical(fields)
        task_op = 'recompute' if grade['revision'] > 1 else 'profile_update'
    else:
        states={}
        for evidence in ev:
            key = str(evidence['knowledge_point_id'])
            state = states.setdefault(key, {'state': 'unknown', 'evidence_ids': [],
                                            'reason': '当前汇总已生效的作业成绩。'})
            state['evidence_ids'].append(str(evidence['id']))
            item_scores = (evidence.get('summary') or {}).get('item_scores', [])
            if item_scores:
                state['scored_item_count'] = state.get('scored_item_count', 0) + len(item_scores)
                state['reason'] = f"已有 {state['scored_item_count']} 条关联题目的有效得分，可查看评分依据。"
        method_kind = 'rule_statistics'
        cap_status = 'not_connected'
        method_version = 'effective-grade-statistics-v1'
        prof_provenance = submission['provenance']
        research_fields_json = '{}'
        task_op = 'projection'

    await execute(db,"INSERT INTO ea.task_run(id,org_id,course_id,requested_by,operation,idempotency_key,input_hash,input_refs,result_refs,status,attempt_count,max_attempts,completed_at) VALUES(:id,:org,:course,:actor,:op,:key,:hash,CAST(:input AS jsonb),CAST(:result AS jsonb),'succeeded',1,1,now())",id=task,org=org,course=course,actor=actor.service_id,op=task_op,key=event_key,hash=digest(manifest),input=canonical({'grade_revision_id':grade['id'],'method_kind':method_kind}),result=canonical({'profile_version_id':profile}))
    await execute(db,"INSERT INTO ea.profile_version(id,org_id,course_id,student_id,version,previous_version_id,trigger_type,trigger_event_key,trigger_grade_id,task_id,method_kind,capability_status,method_version,provenance,evidence_manifest,states,research_fields,input_hash) VALUES(:id,:org,:course,:student,:version,:previous,:trigger,:key,:grade,:task,:mk,:cs,:mv,:prov,CAST(:evidence AS jsonb),CAST(:states AS jsonb),CAST(:rf AS jsonb),:hash)",id=profile,org=org,course=course,student=student,version=previous['version']+1 if previous else 1,previous=previous['id'] if previous else None,trigger='grade_corrected' if grade['revision']>1 else 'grade_effective',key=event_key,grade=grade['id'],task=task,mk=method_kind,cs=cap_status,mv=method_version,prov=prof_provenance,evidence=canonical(manifest),states=canonical(states),rf=research_fields_json,hash=digest({'manifest':manifest,'states':states,'method':method_version}))
    next_binding=await one(db,"SELECT b.id,r.id recipient_id FROM ea.assignment_binding b JOIN ea.assignment_recipient r ON r.binding_id=b.id JOIN ea.resource_version v ON v.id=b.resource_version_id WHERE b.rules_snapshot->'personal_practice' IS NULL AND (v.content->'assessment'->>'kind') IS DISTINCT FROM 'exam' AND (v.source_manifest->'assessment'->>'kind') IS DISTINCT FROM 'exam' AND COALESCE(v.source_manifest->>'resource_kind','exercise')='exercise' AND COALESCE(v.source_manifest->>'resource_purpose','practice')='practice' AND COALESCE(v.content->>'resource_purpose','practice')='practice' AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v.content->'questions') q WHERE COALESCE(q->>'resource_purpose','practice')<>'practice') AND b.org_id=:org AND b.course_id=:course AND r.student_id=:student AND b.status='assigned' AND b.due_at>now() AND NOT EXISTS(SELECT 1 FROM ea.attempt a JOIN ea.submission s ON s.attempt_id=a.id WHERE a.recipient_id=r.id) ORDER BY b.due_at,b.created_at LIMIT 1",org=org,course=course,student=student)
    rec=str(uuid4());can_recommend=bool(next_binding and ev)
    await execute(db,"INSERT INTO ea.recommendation_version(id,org_id,course_id,student_id,profile_version_id,method_version,task_id,provenance,state,reason) VALUES(:id,:org,:course,:student,:profile,'course-deadline-rule-v1',:task,:prov,:state,:reason)",id=rec,org=org,course=course,student=student,profile=profile,task=task,prov=prof_provenance,state='ready' if can_recommend else 'no_content',reason='按课程待交任务及截止时间排序；此为课程规则，不是正式B推荐' if can_recommend else '当前没有新的待交任务，可查看反馈或申请订正')
    if can_recommend:
        await execute(db,'INSERT INTO ea.recommendation_item(org_id,course_id,student_id,recommendation_version_id,rank,knowledge_point_id,evidence_id,binding_id,recipient_id,reason) VALUES(:org,:course,:student,:rec,1,:kp,:ev,:binding,:recipient,:reason)',org=org,course=course,student=student,rec=rec,kp=ev[-1]['knowledge_point_id'],ev=ev[-1]['id'],binding=next_binding['id'],recipient=next_binding['recipient_id'],reason='继续完成当前课程最早截止的未提交任务')
    await execute(db,"INSERT INTO ea.outbox_event(org_id,course_id,event_type,aggregate_type,aggregate_id,deduplication_key,payload,published_at) VALUES(:org,:course,'grade.projected','grade_revision',:grade,:key,CAST(:payload AS jsonb),now())",org=org,course=course,grade=grade['id'],key=str(grade['id']),payload=canonical({'grade_revision_id':grade['id'],'profile_version_id':profile,'method_kind':method_kind,'recommendation_version_id':rec,'processing':'synchronous'}))
    if handoff and (os.getenv('EA_RECOMMENDATION_AUTO') == '1'
                    or (fixture_on and demo_profile_autorun(course))):
        from profiling_bridge import _publish_profile_ready_event
        await _publish_profile_ready_event(
            lambda sql, **kw: execute(db, sql, **kw),
            dict(org_id=org, course_id=course, student_id=student, id=profile, method_kind=method_kind,
                 version=previous['version'] + 1 if previous else 1, capability_status=cap_status,
                 provenance=prof_provenance),
            profile_sha256=handoff['profile_sha256'], catalog_sha256=handoff['catalog_sha256'])
    elif ev and os.getenv('EA_RECOMMENDATION_AUTO') == '1':
        await execute(db, """INSERT INTO ea.outbox_event(org_id,course_id,event_type,aggregate_type,
            aggregate_id,deduplication_key,payload) VALUES(:org,:course,'recommendation.grade_ready',
            'profile_version',:profile,:key,CAST(:payload AS jsonb))""", org=org, course=course, profile=profile,
            key=profile, payload=canonical({'student_id': student, 'provenance': submission['provenance']}))


async def add_grade(db,actor,s,evaluation_id,reason,expected,supersedes,service=False):
    history=await grades(db,s['id']);previous=history[0] if history else None
    if expected!=(previous['revision'] if previous else 0) or str(supersedes or '')!=str(previous['id'] if previous else ''):fail('VERSION_CONFLICT',409,'有效成绩已经变化')
    e=must(await one(db,'SELECT * FROM ea.evaluation WHERE id=:id AND submission_id=:s',id=evaluation_id,s=s['id']))
    if e['source']!=('rule' if service else 'teacher') or e['outcome']!='scored':fail('EVALUATION_NOT_APPLICABLE',409,'只有明确确认的评分可以生效')
    g=must(await one(db,'INSERT INTO ea.grade_revision(org_id,course_id,submission_id,student_id,evaluation_id,revision,supersedes_id,reason,actor_id) VALUES(:org,:course,:submission,:student,:evaluation,:revision,:previous,:reason,:actor) RETURNING *',org=actor.org_id,course=s['course_id'],submission=s['id'],student=s['student_id'],evaluation=evaluation_id,revision=expected+1,previous=previous['id'] if previous else None,reason=reason,actor=actor.service_id if service else actor.principal_id))
    await project_grade(db,actor,s,g)
    return g


async def record_self_report(db,actor,course_id,data,event_key):
    """记录学生本人主动提交的情绪与学习动机反馈（source_type='observation', judgment_source='self_report'）。"""
    import sys
    if actor.role != 'student':
        fail('SCOPE_DENIED', 403, '仅学生本人可主动提交情绪与学习动机反馈')
    await course_row(db, actor, course_id, student_id=actor.user_id)
    org = actor.org_id
    student = actor.user_id
    await execute(db,'SELECT pg_advisory_xact_lock(hashtextextended(:key,0))',key=f'profile:{org}:{course_id}:{student}')

    kp_rows = (await course_knowledge_points(db, org, course_id)).canonical_kps
    if not kp_rows:
        fail('RESOURCE_NOT_FOUND', 404, '课程尚未配置知识点')
    requested_kp = data.get('knowledge_point_id')
    if requested_kp:
        if not any(str(r['id']) == str(requested_kp) for r in kp_rows):
            fail('SCOPE_DENIED', 403, '指定的知识点不属于当前课程')
        target_kp = str(requested_kp)
    else:
        target_kp = str(kp_rows[0]['id'])

    integ = str(_integration_dir())
    if integ not in sys.path:
        sys.path.append(integ)
    repo_root = str(_integration_dir().parents[2])
    if repo_root not in sys.path:
        sys.path.append(repo_root)
    from profiling.mixed_analyzer import EMOTION_LABELS, LEARNING_GOAL_LABELS, SelfReportRecord
    from profiling_runner import rebind_self_report_snapshot, refresh_self_report_in_research_fields

    if data.get('submission_id'):
        latest_sub = await one(db, """SELECT provenance FROM ea.submission WHERE org_id=:org AND course_id=:course
            AND student_id=:student AND id=:submission""",
            org=org, course=course_id, student=student, submission=data['submission_id'])
        if latest_sub is None:
            fail('SCOPE_DENIED', 403, '只能关联本人在当前课程的提交')
    else:
        latest_sub = await one(db,'SELECT provenance FROM ea.submission WHERE org_id=:org AND course_id=:course AND student_id=:student ORDER BY accepted_at DESC LIMIT 1',org=org,course=course_id,student=student)
    ev_prov = str(latest_sub['provenance']) if latest_sub and latest_sub.get('provenance') else 'demo'

    summary_obj = {
        'kind': 'affect_motivation_self_report',
        'emotion_state': data['emotion_state'],
        'emotion_label': EMOTION_LABELS.get(data['emotion_state'], data['emotion_state']),
        'learning_goal': data['learning_goal'],
        'learning_goal_label': LEARNING_GOAL_LABELS.get(data['learning_goal'], data['learning_goal']),
        'self_perceived_difficulty': data.get('self_perceived_difficulty'),
        'submission_id': str(data['submission_id']) if data.get('submission_id') else None,
        'note_text': str(data.get('note_text') or '').strip(),
    }
    src_key = 'self_report:' + digest([org, course_id, student, str(event_key)])
    inserted = await one(
        db,
        "INSERT INTO ea.evidence_event(org_id,course_id,student_id,knowledge_point_id,source_type,provenance,judgment_source,source_event_key,summary,observed_at) VALUES(:org,:course,:student,:kp,'observation',:prov,'self_report',:key,CAST(:summary AS jsonb),now()) ON CONFLICT (org_id,source_event_key,knowledge_point_id) DO NOTHING RETURNING id,observed_at",
        org=org,
        course=course_id,
        student=student,
        kp=target_kp,
        prov=ev_prov,
        key=src_key,
        summary=canonical(summary_obj),
    )
    if inserted is None:
        inserted = must(await one(db, """SELECT id,observed_at FROM ea.evidence_event
            WHERE org_id=:org AND source_event_key=:key AND knowledge_point_id=:kp
            AND course_id=:course AND student_id=:student
            AND source_type='observation' AND judgment_source='self_report'""",
            org=org, course=course_id, student=student, key=src_key, kp=target_kp))

    ev_id = str(inserted['id'])
    previous = await one(db,'SELECT * FROM ea.profile_version WHERE org_id=:org AND course_id=:course AND student_id=:student ORDER BY version DESC LIMIT 1 FOR UPDATE',org=org,course=course_id,student=student)
    new_profile_id = None

    if (previous and previous['method_kind'] == 'research_prototype'
            and previous['provenance'] == ev_prov):
        existing_prof = await one(db,'SELECT id FROM ea.profile_version WHERE org_id=:org AND course_id=:course AND student_id=:student AND trigger_event_key=:key LIMIT 1',org=org,course=course_id,student=student,key=src_key)
        if existing_prof is None:
            sr_rows = await rows(db,"SELECT id,knowledge_point_id,provenance,summary,observed_at FROM ea.evidence_event WHERE org_id=:org AND course_id=:course AND student_id=:student AND source_type='observation' AND judgment_source='self_report' ORDER BY created_at",org=org,course=course_id,student=student)
            sr_objs = []
            for sr in sr_rows:
                if sr.get('provenance') != ev_prov:
                    continue
                s_sum = sr.get('summary') or {}
                obs_ts = sr.get('observed_at')
                obs_iso = obs_ts.astimezone(timezone.utc).isoformat() if isinstance(obs_ts, datetime) else str(obs_ts or '')
                sr_objs.append(SelfReportRecord(
                    evidence_id=str(sr['id']),
                    emotion_state=str(s_sum.get('emotion_state') or 'unspecified'),
                    learning_goal=str(s_sum.get('learning_goal') or 'complete_task'),
                    observed_at=obs_iso,
                    self_perceived_difficulty=s_sum.get('self_perceived_difficulty'),
                    knowledge_point_id=str(sr['knowledge_point_id']),
                    submission_id=s_sum.get('submission_id'),
                    note_text=str(s_sum.get('note_text') or ''),
                ))
            updated_rf, _ = refresh_self_report_in_research_fields(previous.get('research_fields') or {}, sr_objs)
            manifest = list(previous['evidence_manifest'])
            if not any(str(m.get('evidence_id')) == ev_id for m in manifest):
                manifest.append({'evidence_id': ev_id})
            new_prov = ev_prov
            task_id = str(uuid4())
            new_profile_id = str(uuid4())
            store = Path(os.getenv('EA_RECOMMENDATION_INPUT_STORE') or
                         _profiling_storage_dir(org, course_id, student) / 'inputs').expanduser()
            rebind_self_report_snapshot(updated_rf, previous, new_profile_id, store)
            await execute(db,"INSERT INTO ea.task_run(id,org_id,course_id,requested_by,operation,idempotency_key,input_hash,input_refs,result_refs,status,attempt_count,max_attempts,completed_at) VALUES(:id,:org,:course,:actor,'profile_update',:key,:hash,CAST(:input AS jsonb),CAST(:result AS jsonb),'succeeded',1,1,now())",id=task_id,org=org,course=course_id,actor=actor.service_id,key=src_key,hash=digest(manifest),input=canonical({'self_report_evidence_id':ev_id}),result=canonical({'profile_version_id':new_profile_id}))
            await execute(db,"INSERT INTO ea.profile_version(id,org_id,course_id,student_id,version,previous_version_id,trigger_type,trigger_event_key,trigger_grade_id,task_id,method_kind,capability_status,method_version,provenance,evidence_manifest,states,research_fields,input_hash) VALUES(:id,:org,:course,:student,:version,:previous,'rebuild',:key,NULL,:task,:mk,:cs,:mv,:prov,CAST(:evidence AS jsonb),CAST(:states AS jsonb),CAST(:rf AS jsonb),:hash)",id=new_profile_id,org=org,course=course_id,student=student,version=previous['version']+1,previous=previous['id'],key=src_key,task=task_id,mk=previous['method_kind'],cs=previous['capability_status'],mv=previous['method_version'],prov=new_prov,evidence=canonical(manifest),states=canonical(previous['states']),rf=canonical(updated_rf),hash=digest({'manifest':manifest,'states':previous['states'],'self_report':ev_id}))
        else:
            new_profile_id = str(existing_prof['id'])

    return clean({
        'evidence_id': ev_id,
        'profile_version_id': new_profile_id or (str(previous['id']) if previous else None),
        'course_id': course_id,
        'student_id': student,
        'knowledge_point_id': target_kp,
        'observed_at': inserted['observed_at'],
        **summary_obj,
    })
