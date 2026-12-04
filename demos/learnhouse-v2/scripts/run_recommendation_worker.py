"""使用 Demo API 解释器按任务 ID 领取或恢复正式 B 推荐。"""
import argparse
import asyncio
from contextlib import asynccontextmanager, aclosing
from decimal import Decimal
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
    return await run_one(session, args.task_id, args.budget_limit, args.max_calls, *paths)


# 校验命令行授权和预算，输出推荐回执或稳定错误码。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task-id', required=True, type=UUID)
    parser.add_argument('--confirm-paid', required=True, action='store_true')
    parser.add_argument('--budget-limit', required=True, type=Decimal)
    parser.add_argument('--max-calls', required=True, type=int, choices=(1,2))
    args = parser.parse_args()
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
