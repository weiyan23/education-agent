"""Preview a Java generation skill update, or explicitly execute one bounded update."""
import argparse
import hashlib
import json
from pathlib import Path

from generation.skill_update import MAX_UPDATE_CALLS, PROMPT_VERSION, feedback_template, prepare_update, run_skill_update
from profiling.api_client import CachedChatClient, model_config, read_env, send_chat
from profiling.run_store import RecordedTransport, RunStore, atomic_json, fingerprint


def _emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--generation-run', type=Path)
    parser.add_argument('--version', type=int, help='Question draft number, defaulting to the last')
    parser.add_argument('--feedback', type=Path, help='Optional version-bound generation-skill-feedback-v1 JSON')
    parser.add_argument('--output', type=Path, default=Path('runs/skill-update-001'))
    parser.add_argument('--cache', type=Path, default=Path('cache/skill-update'))
    parser.add_argument('--env-file', type=Path, default=Path('.env'))
    parser.add_argument('--max-calls', type=int, choices=range(1, MAX_UPDATE_CALLS+1), default=MAX_UPDATE_CALLS)
    parser.add_argument('--max-output-tokens', type=int, default=6000)
    modes = parser.add_mutually_exclusive_group()
    for option in ('execute', 'status', 'trace'):
        modes.add_argument('--'+option, action='store_true')
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    if args.resume and not args.execute:
        parser.error('--resume requires --execute')
    if args.status or args.trace:
        _emit(RunStore.inspect(args.output, full=args.trace))
        return
    if not args.generation_run:
        parser.error('--generation-run is required to preview or execute')
    if args.max_output_tokens < 1:
        parser.error('--max-output-tokens must be positive')
    source = prepare_update(args.generation_run, version=args.version, feedback_path=args.feedback)
    if not args.execute:
        _emit({'mode': 'preview',
               'status': 'update_available' if source['issues'] else 'no_update',
               'reason': None if source['issues'] else 'no_failure_feedback',
               'generation_run_id': source['generation_run_id'], 'question_id': source['question_id'],
               'version': source['version'], 'question_sha256': source['question_sha256'],
               'parent_profile': source['selection']['profile'],
               'parent_library_sha256': source['selection']['library_sha256'],
               'selected_skill_ids': source['selection']['selected_skill_ids'],
               'issues': source['issues'], 'external_sources': 'submitter_declared',
               'external_feedback_template': feedback_template(source),
               'max_logical_calls': int(bool(source['issues'])),
               'request_limit_including_retries': args.max_calls if source['issues'] else 0,
               'max_output_tokens': args.max_output_tokens})
        return
    client = None
    limit = 0
    if source['issues']:
        settings = read_env(args.env_file)
        limit = min(args.max_calls, int(settings.get('ZZZ_MAX_CALLS', '12')))
        client = CachedChatClient(base_url=settings.get('ZZZ_BASE_URL', ''), api_key=settings.get('ZZZ_API_KEY', ''),
                                  **model_config(settings), cache_dir=args.cache, max_calls=limit,
                                  max_tokens=args.max_output_tokens, timeout=int(settings.get('ZZZ_TIMEOUT', '60')))
    root = Path(__file__).resolve().parent
    code = [Path(__file__).resolve(), root/'generation'/'skill_update.py', root/'generation'/'skills.py',
            root/'generation'/'workflow.py', *sorted((root/'profiling').glob('*.py'))]
    identity = {'source_sha256': fingerprint(source), 'prompt_version': PROMPT_VERSION,
                'version': source['version'], 'generation_run_id': source['generation_run_id'],
                'question_sha256': source['question_sha256'], 'parent_library_sha256': source['selection']['library_sha256'],
                'max_tokens': args.max_output_tokens,
                'requested_max_calls': args.max_calls,
                'implementation_sha256': {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                                          for p in code}}
    if client is not None:
        identity.update(model=client.model, url=client.url, timeout=client.timeout)
    with RunStore(args.output, identity, limit, resume=args.resume, secret=client.key if client else '') as store:
        if client is not None:
            client.transport = RecordedTransport(store, send_chat)
            client.event_sink = store.api_event
        atomic_json(args.output/'manifest.json', {'schema': PROMPT_VERSION, 'identity': identity, 'request_limit': limit})
        result = run_skill_update(store, client, source)
    _emit(result)
    if result['status'] == 'failed':
        raise RuntimeError('Skill update failed; inspect --trace')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        raise SystemExit(str(exc)) from None
