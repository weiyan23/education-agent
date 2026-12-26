# 研究内容二：学生画像与行为序列 · V2.1 阶段交付

更新：2026-12-04。本说明以 V2.1 修复后的代码为准，详细字段见 [接口与契约](docs/research-content-2-contract.md)。

**当前交付是根研究包、CLI 和离线回归。** 已修复改分重建、课程撤权、输出有效性和模拟数据边界；本地事件摄入和 SQLite 版本存储已合入。LearnHouse 在线事件订阅、S08/T11 页面与受认证接口仍待接线。数据格式化函数不是权限服务，合成序列不是研究效果验证。

## 已完成的范围

| 文件 | V2.1 实现 |
|---|---|
| `profiling/events.py` | 9 类事件枚举、结构与内容哈希检查、学生/课程过滤、带时区排序；包括新增 `submission_voided` |
| `profiling/evidence.py` | 证据类型与评分字段校验、有效性检查；新 live 证据携带 `submitted_at`，未知值保留 null |
| `profiling/reconstruction.py` | 显式重建；有效证据进入 `evidence`，旧修订留在 `evidence_history`；保留失效画像和事件指纹，支持本地检查点恢复 |
| `profiling/sequence.py`、`synthetic_sequence.py` | 3 组合成序列的规则演示；真实/未标来源 JSON 只产生未验证行为摘要 |
| `profiling/adapter.py` | 本地推荐/评估导出及 S08/T11 数据格式化；不提供 HTTP 鉴权或权威来源认证 |
| `reconstruct_profile.py`、`run_sequence.py`、`webapp/commands.py` | CLI 及旧本地工作台命令；默认预览，显式执行才落盘 |
| `tests/test_research_two.py`、`tests/test_profiling_integration.py` | 11 项基础样例、22 项边界与跨原推荐/CLI 回归 |

新增 `evidence_kind` 枚举不代表多题型画像算法已完成。原 `StudentProfile` 仍主要分析 Java 作答；教师评分目前参与有效性及修订记录，尚未成为新的多源认知模型。

## 画像持久化与研究工作台

- `profiling/ingestion.py` 将显式提供的 V2 业务事件和本地提交回执转换为研究证据，区分代码、客观题和教师评分并隔离模拟来源。
- `profiling/version_store.py` 和 `profiling/pipeline.py` 提供本地 SQLite 版本链、重复事件防重、当前版本并发检查，以及改分和撤权后的失效重建。
- `demos/learnhouse-v2/integration/profiling_bridge.py` 提供 V2 业务行转换及 PostgreSQL 写入适配器。在线评分流程仍使用课程统计。适配器需要由有权限的调用方接到真实事件事务。
- 根目录研究工作台提供学习记录、资源库和存档评估入口。LearnHouse 的合成时序预览继续显示三组只读样例。

在仓库根目录运行以下命令可读取本地版本链，或将授权范围内的事件文件摄入本地 SQLite。重建默认使用确定性证据投影。显式授权的模型执行另用 `--execute`。

```bash
python manage_profile_store.py --db runs/profile_store.sqlite3 --course java_basics --student stu_01 --history
python manage_profile_store.py --db runs/profile_store.sqlite3 --course java_basics --student stu_01 --event-file path/to/event.json
python manage_profile_store.py --db runs/profile_store.sqlite3 --course java_basics --student stu_01 --rebuild --reason "核对改分后重建"
```

运行 `python -m unittest discover -s tests -p test_profile_persistence.py` 可复测版本存储和事件转换。

## 运行与验证

在仓库根目录运行，以下合成序列命令不调用模型：

```bash
# 仅预览，不生成文件
python run_sequence.py --generate-synthetic

# 显式保存 3 组模拟数据至 runs/synthetic-sequences/
python run_sequence.py --generate-synthetic --execute

# 仅预览分析；追加 --execute 才写出 runs/sequence-demo/sequence.json
python run_sequence.py --sequence-file runs/synthetic-sequences/scenario_1_seq_synth_prog_student_synth_01.json --output runs/sequence-demo
```

画像作废/重建默认预览，不读取模型配置：

```bash
python reconstruct_profile.py --base-profile runs/sample/profile.json --course-id java_basics --revoke-record-id e1 --reason "本地作答作废验证"
```

`--revoke-record-id` 生成 `submission_voided` 事件；改分使用 `--correction-event` 提供含有效 `revised_grade` 的完整事件。课程须与原画像一致；旧画像缺少 `course_id` 时可用 `--course-id` 显式绑定本地范围，这不代表在线授权。默认操作人是 `local-unverified`。重建 `--execute` 可能调用模型，须按项目预算与执行约束使用；输出目录须与旧画像目录分开。

本轮实测命令：

```bash
PYTHONPATH=tests PYTHONDONTWRITEBYTECODE=1 python -B -m unittest test_profiling_integration test_research_two test_recommendation test_student_profile test_profile_update
```

2026-11-26 在 Python 3.10 下 **59 项通过**（22 + 11 + 13 + 8 + 5）。使用模型桩和临时目录，覆盖“live 证据→画像→改分→原推荐 `prepare_context`”、撤权、导出边界、CLI 与恢复；没有连接真实模型、执行 Java 或操作业务数据库。

## 下游交接要点

- **推荐导出**：只接受 completed 且有效的画像；partial/failed/失效/撤权结果不可用于当前推荐。传入课程必须等于画像绑定课程。返回 completed 状态及完整当前 `evidence`、`observations`、`summaries`，可被原根 `prepare_context` 消费；指纹不是数据库 `profile_version_id`。
- **来源状态**：推荐及评估导出显式返回 `integrity_verified=false`、`source_verification_status=unverified_local_input`。结构、范围和哈希检查不证明身份或权威来源；本地 `is_eligible_for_recommendation` 不能替代新版数据库版本校验和在线授权。
- **撤权与历史**：课程撤权使本地结果 inactive/invalidated，禁止自动重新激活；历史证据单独保留。函数不会自动修改在线数据库中的旧版本或权限。
- **S08/T11**：S08 保留逐项观察与计数，使用“有观察记录”而非票数推断总体掌握；失效画像不返回旧卡片。T11 的名单必须由调用方先授权；当前函数本身不完成教师身份、班级归属或 P15 鉴权。
- **合成演示**：输出明确携带 `synthetic_demo_data`、`is_synthetic=true`、`learning_evidence_eligible=false`；`temporal_confidence=none`，单点趋势为 `insufficient_data`。只可称模拟结果变化，不能声称真实掌握提升。

下一阶段需把真实业务事件接到版本存储和受认证页面/API，和 C/D 统一版本及有效证据契约，再验证多源画像、真实时序模型和研究效果。

## 历史提交记录

原作者记录为“200 项，`OK (skipped=3)`，其中新增 11 项”。这是修复前的历史自测记录，不等于 200 项全部执行通过，也不能证明完整功能或零回归。V2.1 本模块复核范围以以上 59 项和实际接线边界为准。

---

## V2.2 动态学生画像升级（2026-12-17）

在既有 V2 在线画像基线上，本轮完成了动态学生画像全面升级：

1. **混合题型与真实模型接入（DeepSeek）**：
   - 新增 `profiling/mixed_analyzer.py`，并在 `demos/learnhouse-v2/integration/profiling_runner.py` 接入 `build_mixed_v2_evidence` 与 `run_mixed_online_profiling`，全面支持 `single_choice`（单选）、`boolean`（判断）、`short_answer`（简答）、`code_text`（Java 代码）等混合题型。
   - 联合分析学生作答内容、逐题得分与教师评语，区分三类错误（**知识理解错误** / **粗心失误** / **格式与语法错误**）及具体错误子类，避免仅因分数或输出格式扣分误判为知识薄弱。
   - 本地接入真实 DeepSeek API 时，在项目根目录创建 `.env`（已被 `.gitignore` 忽略，切勿提交密钥），配置 `ZZZ_BASE_URL=https://api.deepseek.com`、`ZZZ_MODEL=deepseek-chat`、`ZZZ_API_KEY=<你的密钥>`；在 V2 后端启用真实模型需显式配置环境变量 `EA_PROFILING_ENABLE_PAID=1` 与 `EA_PROFILING_ENV_FILE=<.env 的绝对路径>`（如需在本地 Demo 课直接触发真实模型，另加 `EA_PROFILING_ALLOW_DEMO_MODEL=1`）。
2. **五维动态画像与两轮/改分变化**：
   - `learning_state` 教师端返回完整五维画像 `profile_dimensions`（知识点掌握情况与分层 `mastery_tier`、具体错误类型分布、学习行为特征、近期表现、历史变化与 `version_diff_summary`），每项问题均可按 `evidence_id` 查回原题、作答、逐题得分与教师评语。
   - 教师改分（`grade_corrected`）后自动重算并清理旧误判；同时生成标准冻结快照（`recommendation_input`）交给推荐模块消费。
3. **情绪与学习动机主动采集入口**：
   - 新增学生端接口 `POST /api/v1/education/courses/{course_id}/self-reports` 及前端表单（`EducationApp.tsx`），写入原生 `ea.evidence_event(source_type='observation', judgment_source='self_report')` 并刷新画像；未提交自报时严格保持 `unknown`，绝不从成绩猜测情绪。

### V2.2 验证命令与实测结果

在仓库根目录执行以下命令进行离线回归与 V2 集成验证（Windows PowerShell 需先设置 `PYTHONUTF8=1`）：

```bash
# 根目录全量单元测试
python -B -m unittest discover -s tests -p "test_*.py" -v

# LearnHouse V2 混合题型画像与推荐交接集成测试
PYTHONPATH=demos/learnhouse-v2/integration:. python -B -m unittest \
  demos/learnhouse-v2/integration/tests/test_profiling_runner.py \
  demos/learnhouse-v2/integration/tests/test_mixed_profiling_v2.py \
  demos/learnhouse-v2/integration/tests/test_recommendation_input.py \
  demos/learnhouse-v2/integration/tests/test_generation_candidate.py \
  demos/learnhouse-v2/integration/tests/test_resource_view_contract.py -v
```

- **离线回归**：根目录 267 项测试通过（3 项按预期跳过），V2 集成测试 36 项全部通过（含新增 `test_mixed_profiling_v2.py` 混合 4 题型、两轮对比、教师改分重算、情绪自报、学生 A/B/C 差异化及 OpenAPI Schema 校验）。
- **真实 DeepSeek API 与 WSL2 PostgreSQL 14 实库端到端验收**：
  - 在 WSL2 Ubuntu 中通过 `api-venv` 运行全部 20 个 V2 集成测试套件（165 项通过，21 项依赖 `pgserver` 的用例按预期跳过）；
  - 基于真实 Docker PostgreSQL 14 容器与 FastAPI HTTP 接口（零 Mock 数据库/鉴权/触发器）完成了全链路验收：4 题型混合练习发布与布置、学生两轮提交与草稿保存、教师逐题评分、五维画像与三类错误分离落库、两轮对比（`overall_trend=improving`）、教师改分重算（`grade_corrected`）、学生情绪自报接口（422 非法枚举拦截、403 教师越权拦截、200 合法提交与 `Idempotency-Key` 幂等重放、`rebuild` 刷新与 `/evidence/{id}/content` 回溯）、学生端脱敏与越权拦截、真库直读推荐冻结快照校验，以及**真实 DeepSeek API 联调直写 PostgreSQL 14 真库**（`capability_status=connected`、`profiling_mode=model`，精准分离知识理解/粗心失误/格式错误各 1 处）。
- **前端类型检查**：在 WSL2 Ubuntu 中对 `EducationApp.tsx` 执行 `tsc --noEmit` 检查，0 编译错误。

---

## 第三周升级：新知识点接入、改名/别名合并与教师两轮学情对照（2026-12-22）

基于 `main`（`01f4e3c`）最新基线完成第三周动态学生画像全面升级（详细交付材料见 [第三周交付说明](docs/week3-profiling-delivery.md)，参考论文与工程边界见 [参考代码与论文登记](docs/reference-code.md) 及 Word 版 [参考文献与复用说明.doc](docs/参考文献与复用说明.doc)）：

1. **正式知识点接入、改名与别名合并（零 `schema.sql` 改动）**：
   - 新增 `demos/learnhouse-v2/integration/knowledge_point_resolver.py`，复用 `ea.knowledge_point.definition` 解析已确认正式知识点、排除未经教师确认的教材候选项，并支持正式知识点改名（实时展示最新名称）与别名合并（如“或运算”合并到“逻辑或”），历史作答完整查回且按 `submission_id` 去重绝不增加作答次数。
   - 区分教材范围与学习证据：课程新确认但学生未作答的知识点保留为 `unknown`（尚未作答）；已提交未批阅的作业通过 `pending_submissions` 单独展示为“待批阅”，绝不按 0 分计入。
2. **错因保守归因、同分改错因重算与四类复核改判闭环**：
   - 升级 `profiling/mixed_analyzer.py`（提示词 + 离线规则）：客观题仅有错误选项、缺少学生解释且无教师错因确认时，严格保留 `Unknown / insufficient_evidence`（**错因待确认**），不武断断言概念混淆。
   - 升级 `profiling_runner.py` 混合轮次缓存键（绑定 `grade_revision_id` + 逐题得分/评语/正式知识点指纹），确保教师**同分仅改错因**（如 6/10 从遗漏等号改为输出格式问题）时纯净重算、彻底清除旧边界断言。
   - 升级 `practice_outcome.py`：支持补练未评分（待批阅）、未考查原问题、10/10 改善（本次有改善）、6/10 复现（同类问题仍在）与同分改错因全部四类场景；两轮 `long_term_performance` 明确保留 `long_term_status="pending_observation"`（两轮不足以判断是否长期掌握，保留待观察状态）。
   - 情绪与学习动机作为独立维度展示（`affects_mastery_judgment=false`），未填保持未知，不从失分推断情绪，也不因自报改变知识掌握结论。
3. **教师端五维学情展示与自测验证**：
   - 升级 `TeacherOverview.tsx` 与 `EducationApp.tsx`：教师从“作业与批阅 → 查看学情”直达，直观展示原问题、本次表现、下一步建议、待批阅提醒、改名/别名标识与原题/补练双作答核对。
   - 新增 `demos/learnhouse-v2/integration/tests/test_week3_profiling_acceptance.py`（20 分制四题初测 + 甲/乙/丙三名虚拟学生全场景），并在 `demos/learnhouse-v2/deliverables/03-demo/week3-profiling-samples.json` 导出真实 DeepSeek API 脱敏输入/输出样例。

### 第三周验证命令

```bash
# 根目录全量测试
python -B -m unittest discover -s tests -p "test_*.py" -v

# LearnHouse V2 第三周画像与推荐交接全套测试
PYTHONPATH=demos/learnhouse-v2/integration:. python -B -m unittest \
  demos/learnhouse-v2/integration/tests/test_profiling_runner.py \
  demos/learnhouse-v2/integration/tests/test_mixed_profiling_v2.py \
  demos/learnhouse-v2/integration/tests/test_week3_profiling_acceptance.py \
  demos/learnhouse-v2/integration/tests/test_practice_outcome.py \
  demos/learnhouse-v2/integration/tests/test_recommendation_input.py \
  demos/learnhouse-v2/integration/tests/test_generation_candidate.py \
  demos/learnhouse-v2/integration/tests/test_resource_view_contract.py -v
```
