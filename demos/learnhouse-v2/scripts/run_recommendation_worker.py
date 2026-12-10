"""使用 Demo API 解释器处理指定推荐，或监听研究画像/生效评分事件。"""
import argparse
import asyncio
from contextlib import asynccontextmanager, aclosing
from decimal import Decimal, InvalidOperation
import json
import os
import sys
from uuid import UUID
from demo_environment import ROOT, environment


# 复用 Demo 业务会话，并将绝对路径交给执行服务。
async def run(args):
    os.environ.update(environment())
    api = ROOT/'upstream/learnhouse/apps/api'
    sys.path[:0] = [str(api), str(ROOT/'integration'), str(ROOT.parents[1])]
    from recommendation_input import demo_path
    paths = []
    for key in ('EA_RECOMMENDATION_INPUT_STORE','EA_RECOMMENDATION_STORE','EA_RECOMMENDATION_ENV_FILE'):
        if not os.environ.get(key):
            raise ValueError('缺少配置 '+key)
        paths.append(demo_path(os.environ[key]))
    os.environ['EA_RECOMMENDATION_STORE'] = str(paths[1])
    os.chdir(api)
    from src.core.events.database import get_db_session
    from src.education.recommendation_worker import run_one

    # 每次权限复核或导入时独立创建并释放数据库会话。
    @asynccontextmanager
    async def session():
        async with aclosing(get_db_session()) as source:
            yield await anext(source)
    if args.task_id is not None:
        return await run_one(session, args.task_id, args.budget_limit, args.max_calls, *paths,
                             allow_demo_grades=args.include_demo_grades)

    from recommendation_input import AdapterError
    from src.education.recommendation_grades import next_grade_job, next_profile_job
    if os.environ.get('EA_RECOMMENDATION_AUTO') != '1' or not paths[0].is_dir() or not paths[2].is_file():
        raise ValueError('请启用自动推荐并配置私有输入目录和模型配置')
    try:
        budget = Decimal(os.environ.get('EA_RECOMMENDATION_TASK_BUDGET', '0'))
        if (not budget.is_finite() or not args.budget_limit.is_finite() or not 0 < budget <= args.budget_limit
                or budget >= 100000000 or budget != budget.quantize(Decimal('0.000001'))):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError('自动推荐预算无效或超过操作员授权') from None
    handled = 0
    while handled < args.max_tasks:
        next_job = next_profile_job if args.follow_profiles else next_grade_job
        task = await next_job(session, budget, paths[0], allow_demo=args.include_demo_grades)
        if task is None:
            await asyncio.sleep(2)
            continue
        try:
            result = await run_one(session, task, args.budget_limit, args.max_calls, *paths,
                                   allow_demo_grades=args.include_demo_grades)
        except AdapterError as exc:
            if exc.code == 'TASK_NOT_CLAIMABLE':
                continue
            result = {'task_id': str(task), 'error_code': exc.code}
        handled += 1
        print(json.dumps(result, ensure_ascii=False), flush=True)
    return {'processed': handled}


# 校验命令行授权和预算，输出推荐回执或稳定错误码。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--task-id', type=UUID)
    target.add_argument('--follow-grades', action='store_true')
    target.add_argument('--follow-profiles', action='store_true')
    parser.add_argument('--max-tasks', type=int, help='本轮后台进程最多处理的任务数')
    parser.add_argument('--include-demo-grades', action='store_true', help='明确授权本轮使用 Demo 成绩摘要')
    parser.add_argument('--confirm-paid', required=True, action='store_true')
    parser.add_argument('--budget-limit', required=True, type=Decimal)
    parser.add_argument('--max-calls', required=True, type=int, choices=(1,2))
    args = parser.parse_args()
    if (args.follow_grades or args.follow_profiles) and (args.max_tasks is None or args.max_tasks < 1):
        parser.error('--follow-grades/--follow-profiles 需要正数 --max-tasks')
    try:
        print(json.dumps(asyncio.run(run(args)), ensure_ascii=False))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        detail = getattr(exc, 'detail', None)
        code = detail.get('code') if isinstance(detail, dict) else getattr(exc, 'code', None)
        raise SystemExit(code or 'WORKER_FAILED') from None


if __name__ == '__main__':
    main()
