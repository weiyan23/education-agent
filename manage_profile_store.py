"""研究内容二持久化仓库管理命令行工具。

支持将真实学习事件 JSON 摄入并推进画像版本持久化，查看历史版本谱系，以及显式触发重建。
默认不消耗付费模型额度；仅在传入 --execute 且凭证有效时才执行受控模型推断。
"""
import argparse
import json
from pathlib import Path

from profiling.api_client import CachedChatClient, model_config, read_env, send_chat
from profiling.pipeline import ProfileEventPipeline
from profiling.version_store import SQLiteProfileVersionStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path('runs/profile_store.sqlite3'), help='SQLite 持久化库路径')
    parser.add_argument('--org', type=str, default='default', help='组织 ID')
    parser.add_argument('--course', type=str, required=True, help='课程 ID')
    parser.add_argument('--student', type=str, required=True, help='学生 ID')
    parser.add_argument('--catalog', type=Path, default=Path('config/java-basics.json'), help='知识点目录 JSON')
    parser.add_argument('--event-file', type=Path, help='待摄入的真实事件 JSON 文件')
    parser.add_argument('--action', choices=('ingest', 'history', 'rebuild'), help='统一动作模式')
    parser.add_argument('--history', action='store_true', help='查看学生当前画像及完整不可变版本链')
    parser.add_argument('--rebuild', action='store_true', help='从库内纯净有效证据显式重建新版本')
    parser.add_argument('--reason', type=str, default='manual_cli_rebuild', help='重建或操作原因')
    parser.add_argument('--operator-id', type=str, default='teacher_01', help='操作者 ID')
    parser.add_argument('--output', type=Path, help='可选结果输出目录（兼容工作台命令调度）')
    parser.add_argument('--env-file', type=Path, default=Path('.env'), help='模型配置文件路径（仅 --execute 时读取）')
    parser.add_argument('--cache', type=Path, default=Path('cache/profile-store'), help='模型缓存目录')
    parser.add_argument('--max-calls', type=int, choices=range(1, 13), default=12)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--execute', action='store_true', help='显式允许调用配置好的模型，默认仅确定性投影')
    mode.add_argument('--preview', action='store_true', help='预览操作，不打开数据库或读取模型配置')

    args = parser.parse_args()
    action = args.action
    if action is None:
        if args.event_file:
            action = 'ingest'
        elif args.rebuild:
            action = 'rebuild'
        elif args.history:
            action = 'history'
    if action is None:
        parser.error('请指定 --event-file、--rebuild、--history 或 --action 操作之一')
    if action == 'ingest' and not (args.event_file and args.event_file.is_file()):
        parser.error(f'事件文件不存在: {args.event_file}')
    if args.preview:
        print(json.dumps({'status': 'preview', 'action': action, 'org_id': args.org,
                          'course_id': args.course, 'student_id': args.student}, ensure_ascii=False))
        return
    catalog = json.loads(args.catalog.read_text(encoding='utf-8-sig')) if args.catalog.is_file() else {'concepts': {}}

    client = None
    if args.execute and action != 'history':
        settings = read_env(args.env_file)
        limit = min(args.max_calls, int(settings.get('ZZZ_MAX_CALLS', '12')))
        client = CachedChatClient(
            base_url=settings.get('ZZZ_BASE_URL', ''),
            api_key=settings.get('ZZZ_API_KEY', ''),
            **model_config(settings, profiling=True),
            cache_dir=args.cache,
            max_calls=limit,
            max_tokens=int(settings.get('ZZZ_MAX_TOKENS', '1500')),
            timeout=int(settings.get('ZZZ_TIMEOUT', '60')),
        )
        client.transport = send_chat

    with SQLiteProfileVersionStore(args.db) as store:
        pipeline = ProfileEventPipeline(store, client=client, catalog=catalog)
        if action == 'ingest':
            raw_event = json.loads(args.event_file.read_text(encoding='utf-8-sig'))
            res = pipeline.ingest_and_apply(raw_event, catalog=catalog)
        elif action == 'rebuild':
            res = pipeline.rebuild_from_store(
                org_id=args.org,
                course_id=args.course,
                student_id=args.student,
                reason=args.reason,
                operator_id=args.operator_id,
                catalog=catalog,
            )
        else:
            res = {
                'org_id': args.org,
                'course_id': args.course,
                'student_id': args.student,
                'current': store.get_current_profile(args.org, args.course, args.student),
                'versions': store.list_versions(args.org, args.course, args.student),
            }
        if args.output is not None:
            args.output.mkdir(parents=True, exist_ok=True)
            (args.output / 'profile-store-result.json').write_text(
                json.dumps(res, ensure_ascii=False, indent=2),
                encoding='utf-8',
            )
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
