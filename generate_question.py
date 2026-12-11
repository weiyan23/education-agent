"""Preview Java generation; --execute explicitly enables bounded paid calls."""
import argparse
import hashlib
import json
from pathlib import Path

from profiling.api_client import CachedChatClient, read_env, send_chat, model_config
from profiling.run_store import RunStore, RecordedTransport, atomic_json, fingerprint
from recommendation.history import load_usage_history
from recommendation.context import prepare_context, build_generation_request, build_course_request
from generation.workflow import PROMPT_VERSION, generation_call_limit, load_recommendation, run_generation, validate_request
from generation.live_preview import LivePreview
from generation.skills import DEFAULT_SKILL_PROFILE, load_skill_selection, profile_options


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--recommendation-run', type=Path)
    parser.add_argument('--catalog', type=Path, default=Path('config/java-basics.json'))
    parser.add_argument('--profile', type=Path)
    parser.add_argument('--usage-history', type=Path, help='Explicit question-usage-sources-v1 manifest')
    audience = parser.add_mutually_exclusive_group()
    audience.add_argument('--student')
    audience.add_argument('--course-id')
    parser.add_argument('--resource-kind', choices=('exercise', 'lesson'), default='exercise')
    parser.add_argument('--scope', nargs='+')
    parser.add_argument('--targets', nargs='+')
    parser.add_argument('--requirement', action='append', default=[])
    skill_options = parser.add_mutually_exclusive_group()
    skill_options.add_argument('--skill-profile', choices=[v['value'] for v in profile_options()],
                               help='Saved skill version; defaults to '+DEFAULT_SKILL_PROFILE)
    skill_options.add_argument('--skill-library', type=Path, help='Saved candidate-library.json for continued research')
    parser.add_argument('--output', type=Path, default=Path('runs/generation-001'))
    parser.add_argument('--cache', type=Path, default=Path('cache/generation'))
    parser.add_argument('--env-file', type=Path, default=Path('.env'))
    parser.add_argument('--max-calls', type=int, choices=range(1, 9), default=8)
    parser.add_argument('--max-output-tokens', type=int, default=6000,
                        help='Generation/review output budget including reasoning; independent of profiling ZZZ_MAX_TOKENS')
    parser.add_argument('--stream-preview', action='store_true',
                        help='Stream model response chunks into the private draft preview')
    for option in ('execute', 'resume', 'status', 'trace'):
        parser.add_argument('--'+option, action='store_true')
    args = parser.parse_args()
    if args.max_output_tokens < 1: parser.error('--max-output-tokens must be positive')
    if args.status or args.trace:
        if args.execute or args.resume: parser.error('Inspection cannot be combined with execution')
        print(json.dumps(RunStore.inspect(args.output, full=args.trace), ensure_ascii=False, indent=2)); return
    if args.resume and not args.execute: parser.error('--resume requires --execute')
    inputs = {}
    def read(path, name):
        data = path.read_bytes(); inputs[name] = {'file': str(path), 'sha256': hashlib.sha256(data).hexdigest()}
        return json.loads(data.decode('utf-8-sig'))
    if args.resource_kind == 'lesson' and not args.course_id:
        parser.error('Lesson generation requires course scope')
    if args.course_id:
        if args.profile or args.usage_history or args.recommendation_run:
            parser.error('Course preparation accepts only course materials and teaching goals')
        req = build_course_request(read(args.catalog, 'catalog'), args.course_id, args.scope,
                                   args.targets, args.requirement, args.resource_kind)
    elif args.recommendation_run:
        if args.student or args.scope or args.targets or args.profile or args.requirement or args.usage_history:
            parser.error('Use either an unchanged recommendation run or explicit teacher inputs')
        req = load_recommendation(args.recommendation_run)
        read(args.recommendation_run/'recommendation.json', 'recommendation')
        read(args.recommendation_run/'context.json', 'context')
    else:
        if not args.student or not args.scope or not args.targets or not args.requirement:
            parser.error('Teacher entry requires --student --scope --targets and --requirement')
        catalog = read(args.catalog, 'catalog')
        profile = read(args.profile, 'profile') if args.profile else None
        history = load_usage_history(args.usage_history,args.student) if args.usage_history else None
        if args.usage_history: read(args.usage_history,'usage_history')
        ctx = prepare_context(catalog, student_id=args.student, allowed_concept_ids=args.scope,
            goal_concept_ids=args.targets, requirements=args.requirement, profile=profile, usage_history=history)
        req = build_generation_request(ctx, selected_concept_ids=args.targets, reason='教师直接指定目标与要求')
    validate_request(req)
    skills = load_skill_selection(req['target_concept_ids'],
        profile=args.skill_profile or DEFAULT_SKILL_PROFILE, library_path=args.skill_library)
    if args.skill_library:
        inputs['skill_library'] = {'file': str(args.skill_library), 'library_sha256': skills['library_sha256']}
    print(json.dumps({'mode': 'execute' if args.execute else 'preview', 'request_sha256': fingerprint(req),
        'usage_history_supplied':'question_usage' in req,'question_usage_records':len(req.get('question_usage',[])),
        'target_source': req['target_source'], 'target_concept_ids': req['target_concept_ids'],
        'max_content_revisions': 1, 'max_logical_calls': 4, 'request_limit_including_retries': args.max_calls,
        'max_output_tokens': args.max_output_tokens,
        'skill_selection': {k: skills[k] for k in ('profile', 'selected_skill_ids', 'provenance')},
        'java_execution': 'separate_explicit_approval', 'ready_for_student': False}, ensure_ascii=False, indent=2), flush=True)
    if not args.execute: return
    settings = read_env(args.env_file)
    limit = generation_call_limit(settings, args.max_calls)
    client = CachedChatClient(base_url=settings.get('ZZZ_BASE_URL', ''), api_key=settings.get('ZZZ_API_KEY', ''),
        **model_config(settings, generation=True), cache_dir=args.cache, max_calls=limit,
        max_tokens=args.max_output_tokens, timeout=int(settings.get('ZZZ_TIMEOUT', '60')), stream=args.stream_preview)
    base = Path(__file__).resolve().parent
    code = [Path(__file__).resolve(), *sorted((base/'generation').glob('*.py')),
        *sorted((base/'recommendation').glob('*.py')), *sorted((base/'profiling').glob('*.py')),
        *sorted((base/'submissions').glob('*.py')),base/'verify_java.py']
    identity = {'request_sha256': fingerprint(req), 'inputs': inputs, 'prompt_version': PROMPT_VERSION,
        'skill_selection_sha256': fingerprint(skills), 'stream_preview': args.stream_preview,
        'model': client.model, 'stage_models': client.stage_models, 'url': client.url, 'max_tokens': client.max_tokens, 'timeout': client.timeout,
        'max_content_revisions': 1, 'execution_policy': 'separate_explicit_approval',
        'implementation_sha256': {str(p.relative_to(base)): hashlib.sha256(p.read_bytes()).hexdigest() for p in code}}
    with RunStore(args.output, identity, limit, resume=args.resume, secret=client.key) as store:
        transport = send_chat
        if args.stream_preview:
            preview = LivePreview(store.path)

            def transport(url, key, payload, timeout):
                step = store.active_step
                preview.begin(step)
                try:
                    return send_chat(url, key, payload, timeout,
                                     on_delta=preview.append if step.endswith('.generate') else None)
                finally:
                    preview.flush()

        client.transport = RecordedTransport(store, transport); client.event_sink = store.api_event
        atomic_json(args.output/'manifest.json', {'schema': 'generation-run-v1', 'identity': identity, 'request_limit': limit})
        result = run_generation(store, client, req, skill_selection=skills)
        print(json.dumps({k: result[k] for k in ('question_id', 'status', 'requests_reserved', 'ready_for_student')}, ensure_ascii=False, indent=2))
        if result['status'] == 'failed': raise RuntimeError('Generation failed; inspect --trace')


if __name__ == '__main__':
    try: main()
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        raise SystemExit(str(exc)) from None
