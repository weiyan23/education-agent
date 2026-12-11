# 任务三 · 基于动态画像的正式 B 推荐

学生可以为当前课程和画像版本登记推荐任务。后台按任务号调用正式 B 推荐流程，把结果写回业务端。学生随后可以查看任务状态、读取推荐，也可以取消任务或恢复已生成但尚未交回的结果。

实现以 `integration/demo-v2.1-2026-11-26` 的原提交 `02ac7be` 为基线。手动登记仍使用已配置的可信研究画像。自动流程从新生效成绩读取当前学生的成绩证据版本。[组员提交](https://github.com/Shengrx-666/education-agent/tree/feature/new_recommendation)

## 让生效成绩触发推荐

1. 给 Demo API 和 worker 配置 `EA_RECOMMENDATION_AUTO=1`。在 `demos/learnhouse-v2` 启动 API。成绩生效时，系统将评分、画像版本和处理事件在同一事务中保存。解释题在教师确认评分后触发，改分会产生新版本。
2. 为 worker 准备源码目录以外的私有结果目录和模型配置文件。设置 `EA_RECOMMENDATION_INPUT_STORE`、`EA_RECOMMENDATION_STORE`、`EA_RECOMMENDATION_ENV_FILE` 和 `EA_RECOMMENDATION_TASK_BUDGET`。预算须在课程策略和操作员授权内。
3. 操作员按授权运行以下示例。每个任务仍有独立的模型请求上限。处理完指定数量的任务后退出，等待新成绩期间可用 `Ctrl+C` 停止。本地 Demo 成绩带 `demo` 来源，操作员显式加 `--include-demo-grades` 才会纳入本轮授权。

```bash
.runtime/api-venv/bin/python scripts/run_recommendation_worker.py \
  --follow-grades --max-tasks 1 --budget-limit 1 --max-calls 1 --confirm-paid
```

学生在课程的“学习状态与建议”读取正式 B 结果。模型输入包含课程范围、实际作业总分和已生效的逐题得分。逐题得分按原题绑定的知识点关联。共同考查多个知识点的题目保留整题分数。旧记录缺少逐题分数时使用总分证据。模型输入不含答卷正文、教师评语或笔记，评分证据不直接产生掌握结论。已被新版本替换的任务会被拒绝。按任务号的手动运行和产物恢复入口仍可使用。

## 监听完整研究画像

在已配置且获得本轮执行授权的推荐 worker 中，使用 `--follow-profiles` 代替 `--follow-grades`，并保留 `--max-tasks`、课程预算和模型请求次数限制。两种监听模式不能在同一个 worker 命令里同时开启。前者只消费与完整 `research_prototype` 落库同一事务写入的 `recommendation.profile_ready` 事件。

普通评分仍保存规则统计，不能当作研究画像。完整研究画像必须由上游研究流程提供并调用桥接写入；合并推荐代码不会自动开启推荐 worker 或自动调用付费模型。学生可在学习状态中查看推荐进度和失效原因。

离线可用 `test_profile_persistence.py`、`test_recommendation_profile_event.py`、`test_recommendation_student_status.py` 和 `test_recommendation_lifecycle.py` 分别验证写入、事件、查询和恢复。

## 实现功能与代码位置

| 环节 | 实现与可观察结果 | 对应文件 |
|---|---|---|
| 登记并冻结输入 | 学生按预期画像版本提交请求。登记时记录画像与候选目录的内容指纹、课程范围、任务上下文及预算，供执行时复核。 | [recommendation_input.py](integration/recommendation_input.py)、[recommendation_import.py](upstream/learnhouse/apps/api/src/education/recommendation_import.py) |
| 领取并执行正式 B | 操作员按任务号启动 worker。worker 领取任务、检查策略与授权，校验冻结输入并调用正式 B。模型可以给出推荐，也可以返回证据不足。 | [run_recommendation_worker.py](scripts/run_recommendation_worker.py)、[recommendation_worker.py](upstream/learnhouse/apps/api/src/education/recommendation_worker.py)、[recommendation_execution.py](integration/recommendation_execution.py)、[business.py](upstream/learnhouse/apps/api/src/education/business.py) |
| 自动交回业务端 | 校验已封存结果，在同一事务内写入推荐版本、练习条目、交接事件和任务回执。重复交回可取得原回执。 | [recommendation_artifact.py](integration/recommendation_artifact.py)、[recommendation_import.py](upstream/learnhouse/apps/api/src/education/recommendation_import.py) |
| 查询、取消与恢复 | 学生查询本人任务。取消后执行代次递增，旧执行结果无法提交。交回失败且已有可验证产物时，恢复命令复用原结果。 | [business_routes.py](upstream/learnhouse/apps/api/src/education/business_routes.py)、[recommendation_lifecycle.py](upstream/learnhouse/apps/api/src/education/recommendation_lifecycle.py) |
| 接口契约 | 同步任务状态、命令及结果引用的数据结构，供前后端联调。 | [business_schema.json](upstream/learnhouse/apps/api/src/education/business_schema.json)、[openapi.json](deliverables/02-design/openapi.json) |

## 如何测试

### 1. 进入 Demo 目录

从仓库内任一目录执行。使用包含本次改动的工作树，以普通 Ubuntu 用户运行；数据库用例会用 `initdb` 建立临时 PostgreSQL。

```bash
cd "$(git rev-parse --show-toplevel)/demos/learnhouse-v2"
ls integration/tests/test_recommendation*.py
```

### 2. 运行推荐专项测试

下面的命令需要 `uv`。首次运行需要能安装所列依赖。测试使用合成学生和固定模型回复，无需供应商 API 密钥，也无需启动本地业务 API。

```bash
uv run --no-project --isolated --python 3.12 \
  --with fastapi --with sqlmodel --with 'sqlalchemy[asyncio]' \
  --with httpx --with jsonschema --with pgserver --with 'psycopg[binary]' \
  python -m unittest discover -s integration/tests -p 'test_recommendation*.py' -v
```

在本次交付版本上，完整通过的标志是末尾显示 `Ran 57 tests` 和 `OK`，且没有跳过项。若出现 `OK (skipped=...)`，查看各条 `skipped` 后面的原因；缺少 HTTP 或临时 PostgreSQL 依赖会跳过部分联调测试。

### 3. 按功能定位测试

只验证某一环节时，把上面命令的 `-p 'test_recommendation*.py'` 换成对应的单个测试文件名，保留其余参数。

| 要验证的环节 | 测试文件 | 核对重点 |
|---|---|---|
| 冻结输入 | [test_recommendation_input.py](integration/tests/test_recommendation_input.py) | 画像版本、证据映射、快照隔离和篡改检测 |
| 执行与产物 | [test_recommendation_worker.py](integration/tests/test_recommendation_worker.py) | 正式 B CLI、证据不足、撤权、重复执行和产物完整性 |
| 自动交回 | [test_recommendation_handoff.py](integration/tests/test_recommendation_handoff.py) | 从 HTTP 登记到临时数据库落库，再核对学生可读的推荐与任务回执 |
| 状态、取消与恢复 | [test_recommendation_lifecycle.py](integration/tests/test_recommendation_lifecycle.py) | 跨学生访问、运行中取消、共享目录恢复、事务回滚及接口契约一致性 |

已有业务环境的导入验收脚本见 [check_recommendation_import.py](scripts/check_recommendation_import.py)。

## 接口验收时看什么

以下路径相对于教育业务 API 的路由前缀。

登记要求服务端 `EA_RECOMMENDATION_INPUT_STORE` 指向私有输入目录，业务画像的研究字段需绑定画像和知识目录的内容指纹。付费任务另需课程策略预算、`EA_RECOMMENDATION_TASK_BUDGET`、共享结果目录 `EA_RECOMMENDATION_STORE` 和模型配置 `EA_RECOMMENDATION_ENV_FILE`。操作员按授权和任务额度在 Demo 目录运行 `scripts/run_recommendation_worker.py`，使用 `--task-id`、`--budget-limit`、`--max-calls` 和 `--confirm-paid`。该命令按指定任务执行，结果恢复复用已封存产物。

1. **登记**。学生调用 `POST /courses/{course}/students/{student}/recommendations/jobs?profile_version_id={uuid}`，传入 `Idempotency-Key`，保存响应中的 `task_id`。
2. **核对交回**。worker 完成后，查询 `GET /tasks/{task_id}`。对成功任务，记录回执中的 `recommendation_version_id`；在画像仍有效且未产生更新推荐时，同一学生读取 `GET /courses/{course}/students/{student}/recommendations`，返回的 `id` 应与回执一致。
3. **验证取消**。另选一个 `can_cancel=true` 的任务，向 `POST /tasks/{task_id}/commands` 发送 `command=cancel`、当前 `expected_execution_epoch` 和 `reason`。请求头携带最新查询的 `etag` 作为 `If-Match`，并提供本次命令的 `Idempotency-Key`。再次查询应看到 `cancelled`，迟到的结果无法覆盖该状态。
4. **验证恢复**。选取 `recovery_state=handoff_ready` 的任务，使用相同的命令接口和并发校验字段发送 `recover`，为新命令使用新的幂等键。核对恢复后的推荐版本与回执；模型调用次数应保持不变。可用生命周期测试稳定复现该场景。

## 本次复验结果

2026-12-03 使用上述完整依赖命令复跑，推荐专项 57 项全部通过，跳过 0 项。测试覆盖真实 FastAPI 路由、正式 B CLI 和临时 PostgreSQL；模型响应由测试固定。付费供应商调用和浏览器页面需在部署环境单独验收。
