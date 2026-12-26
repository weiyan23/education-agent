# 研究内容二（动态学生画像）· 第三周交付说明

> 12 月 26 日已完成与教材和推荐的联调，最新复测见[三名虚拟学生的两轮结果](../demos/learnhouse-v2/README.md#12-月-26-日画像与教材联调)。下文保留原分支交付时的样例与结果。

> **负责人**：易杨稀
> **交付日期**：2026-12-22
> **参考任务书**：《教育智能体第三周详细任务》

---

## 一、代码与分支信息

- **开发基线**：`upstream/main` @ `01f4e3c`（已干净快进同步）
- **开发分支**：`task/yiyangxi-student-profiling`
- **提交号（Commit）**：f142a41（组员原始交付，以下记录保留当时的测试环境与结果）
- **核心新增与改动文件**：
  - `demos/learnhouse-v2/integration/knowledge_point_resolver.py`（新增：正式知识点规范化、未确认候选项过滤、改名最新名称与别名合并解析器）
  - `profiling/mixed_analyzer.py`（升级：客观题无解释/无评语“错因待确认”保守红线、`-20` 临界边界匹配、`pending_grading_count`、两轮 `long_term_status=pending_observation`、情绪动机独立标记 `affects_mastery_judgment=false`）
  - `demos/learnhouse-v2/integration/profiling_runner.py`（升级：别名合并 UUID 规范化与 `freeze_online_projection` 跨合并历史证据绑定、同分改评语指纹缓存键纯净重算）
  - `demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/practice_outcome.py`（升级：未评分补练待批阅提示、未考查原问题提示、同分改错因为输出格式时不再断言原问题、别名合并后跨轮对齐）
  - `demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/business.py` & `business_schema.json`（升级：接入知识点规范化解析、未作答新知识点保留 `unknown`、新增 `pending_submissions` 待批阅列表与 `knowledge_point_catalog`）
  - `demos/learnhouse-v2/upstream/learnhouse/apps/web/components/education/TeacherOverview.tsx` & `EducationApp.tsx`（升级：教师端“作业与批阅 → 查看学情”直达、待批阅不按 0 分计提示、已合并别名与未作答新知识点标签、错因待确认与长期掌握待观察标识、情绪动机独立声明）
  - `demos/learnhouse-v2/integration/tests/test_week3_profiling_acceptance.py`（新增：甲/乙/丙 20 分制四题全场景验收测试）
  - `demos/learnhouse-v2/deliverables/03-demo/week3-profiling-samples.json`（新增：真实 DeepSeek API 脱敏输入与实际输出样例）
  - `docs/reference-code.md` & `docs/参考文献与复用说明.doc`（同步更新参考文献与工程边界说明）

---

## 二、运行方法

### 1. 环境与配置项
- Python 3.10+（推荐仓库根目录 Python 或 WSL2 `demos/learnhouse-v2/.runtime/api-venv/bin/python`）
- 离线确定性测试无需网络与 API Key；
- 如需启用真实 DeepSeek 模型分析，在仓库根目录配置 `.env`（已被 `.gitignore` 忽略，**严禁提交**）：
  - `ZZZ_BASE_URL=https://api.deepseek.com`
  - `ZZZ_MODEL=deepseek-chat`
  - `ZZZ_API_KEY=<个人密钥>`
  - 在 V2 后端显式开启：`EA_PROFILING_ENABLE_PAID=1`、`EA_PROFILING_ENV_FILE=<.env 绝对路径>`（本地 Demo 课需额外开启 `EA_PROFILING_ALLOW_DEMO_MODEL=1`）。

### 2. 复现与自测命令
在仓库根目录运行（Windows 需先设置 `PYTHONUTF8=1`）：

```bash
# 1) 第三周甲/乙/丙全场景、别名合并/改名、四类复核改判与错因待确认验收
PYTHONPATH=demos/learnhouse-v2/integration:. python -B -m unittest \
  demos/learnhouse-v2/integration/tests/test_week3_profiling_acceptance.py -v

# 2) 全套 V2 画像、补练对照与推荐输入回归
PYTHONPATH=demos/learnhouse-v2/integration:. python -B -m unittest \
  demos/learnhouse-v2/integration/tests/test_profiling_runner.py \
  demos/learnhouse-v2/integration/tests/test_mixed_profiling_v2.py \
  demos/learnhouse-v2/integration/tests/test_week3_profiling_acceptance.py \
  demos/learnhouse-v2/integration/tests/test_practice_outcome.py \
  demos/learnhouse-v2/integration/tests/test_recommendation_input.py \
  demos/learnhouse-v2/integration/tests/test_generation_candidate.py \
  demos/learnhouse-v2/integration/tests/test_resource_view_contract.py -v

# 3) 根目录全量单元测试
python -B -m unittest discover -s tests -p "test_*.py" -v
```

---

## 三、测试材料（输入样例、实际输出与测试记录）

- **测试用稳定知识点编号与名称映射表**（仅位于测试脚本中，业务代码零硬编码）：
  | 测试知识点编号 | 知识点名称 | 说明 |
  | :--- | :--- | :--- |
  | `ch5.relational_expr` | 关系表达式 | 第 1 题单选（2 分） |
  | `ch5.logical_or` | 逻辑或（改名测试后为“逻辑或运算”） | 第 2 题判断（4 分）；正式合并目标 |
  | `ch5.or_op_alias` | 或运算 | 别名合并测试旧编号，合并至 `ch5.logical_or` |
  | `ch5.branch_order` | 分支判断顺序 | 第 3 题简答（4 分） |
  | `ch5.conditional_branch` | 温度分档覆盖 | 第 4 题编程（10 分） |
  | `ch5.short_circuit_new` | 短路求值（教材新确认） | 新确认但学生未作答，验证保留 `unknown` |
  | `ch5.unconfirmed_cand` | 待审核候选知识点 | `confirmed=false`，验证不进入画像与推荐 |
- **真实 DeepSeek API 输入与实际输出样例**：完整脱敏 JSON 见 [week3-profiling-samples.json](../demos/learnhouse-v2/deliverables/03-demo/week3-profiling-samples.json)，包含：
  1. 学生乙初测 16/20（q4 漏 −20 ℃ 等号）→ 真实模型精准识别 `q4: careless_mistake / boundary_omission`，q1–q3 零误报；
  2. 学生乙补练同分 6/10 复核改判为输出格式空格问题 → 真实模型精准识别 `f1: format_or_syntax / output_format_error`，不再断言漏等号，长期表现输出 `long_term_status=pending_observation`；
  3. 客观题仅有错误选项无解释与教师确认 → 真实模型严格返回 `Unknown / insufficient_evidence`（错因待确认），不武断断言概念混淆。
- **自动化回归测试记录**：
  - 根目录 `tests/` 全量：**313 项通过**（3 项按预期跳过）；
  - LearnHouse V2 集成回归套件：Windows 定向回归 **51 项通过**，WSL2 `api-venv` 全量 V2 集成测试 **232 项通过**（47 项按预期跳过）；
  - **Docker PostgreSQL 14 真库 + FastAPI HTTP + DeepSeek 全链路验收（零 Mock 数据库/鉴权/触发器）**：
    - 在克隆隔离库 `ea_v2_week3_verify` 上完整通过 11 项真库验收：待批阅不按 0 分计、教材新确认未答知识点=`unknown`、未确认候选项排除、补练未评分→`inconclusive`、10/10→`improved`（本次有改善）、6/10→`recurring`（同类问题仍在，重批未增提交次数）、同分 6/10 错因改为输出格式清除旧边界断言、纯客观题自动 0/4 无评语→`Unknown / insufficient_evidence`（错因待确认）、遵循 `ea.knowledge_point` append-only 触发器的 `version=2` 改名（逻辑或运算）与别名合并（逻辑或+或运算）历史保留及推荐冻结快照真库直读、情绪动机独立不改掌握结论，以及**真实 DeepSeek API 直写 PostgreSQL 14 真库**（`capability_status=connected`, `q4: careless_mistake / boundary_omission`）；
  - 前端 `TeacherOverview.tsx` & `EducationApp.tsx`：WSL2 `tsc --noEmit` 0 报错，`bun test tests/education-teacher-overview.test.mjs` **5 项全部通过**。

---

## 四、接口说明与模拟数据切换方式

### 1. 读写字段与核心接口
- **读取学情接口**：`GET /api/v1/education/courses/{course_id}/students/{student_id}/learning-state`
  - 保留原有 `states`、`profile_dimensions`、`exposed_issues`、`observations`、`practice_outcomes`、`self_reports`、`student_profile_overview` 等全部字段；
  - 新增可选字段：
    - `pending_submissions`：已提交待批阅列表（`submission_id`, `title`, `submitted_at`, `personal_practice`, `status="pending_grading"`），不按 0 分计入；
    - `knowledge_point_catalog`：课程已确认正式知识点目录（`id`, `code`, `label`, `aliases`），排除未确认候选项并反映最新改名与别名合并；
  - `profile_dimensions` 增量字段：`learning_behavior.pending_grading_count`、`long_term_performance.long_term_status`（`pending_observation` / `observed`）、`affect_and_motivation.affects_mastery_judgment`（恒为 `false`）。
- **知识点改名与别名合并数据约定（复用 `ea.knowledge_point` append-only 版本列与 `definition` JSONB，零 DDL 改动）**：
  - 未确认候选项：`{"status": "candidate", "confirmed": false}`；
  - 正式知识点改名与别名合并（严格遵守 `schema.sql` 对 `ea.knowledge_point` 的 append-only 不可变触发器）：插入同 `code`、`version = 旧版本 + 1` 的新行并更新 `label`（如“逻辑或运算”），在 `definition` 中写 `{"confirmed": true, "aliases": ["或运算", "逻辑或"], "merged_from_codes": ["ch5.or_op_alias"], "merged_from_ids": ["<old_uuid>"]}`；解析器自动按 `(code, version)` 将低版本行及被合并旧行归并至最新正式版本。
- **下游推荐模块交接**：继续沿用 `ea.profile_version.research_fields->'recommendation_input'` 内容寻址快照（`profile_sha256` + `catalog_sha256`），别名合并后的正式知识点编号与改判后的最新错因自动生效。

### 2. 模拟数据位置与切换正式数据方式
- **模拟数据仅存在于**：`demos/learnhouse-v2/integration/tests/test_week3_profiling_acceptance.py`（内存 `_DummyDB`、测试知识点映射 `WEEK3_TEST_KP_MAP`、甲/乙/丙四题初测与补练样例）及 `FixtureMixedProfilingClient`。
- **切换为正式接口**：
  - 教材解析与知识点确认联调时，只要乐同学/统筹人将教师确认、改名、别名合并结果写入 `ea.knowledge_point` 表（按上述 `definition` 约定），`business.py` 与 `knowledge_point_resolver.py` **无需任何业务代码改动**即可自动读取正式知识点；
  - 生产/实测模型切换时，配置 `.env` 并开启 `EA_PROFILING_ENABLE_PAID=1` 与 `EA_PROFILING_ENV_FILE`，即可自动从离线 `FixtureMixedProfilingClient` 切换为真实 DeepSeek 模型分析。

---

## 五、完成情况

- **已完成**：
  - 教材新确认知识点接入（未作答保留 `unknown`、未确认候选项严格排除）；
  - 正式知识点改名与别名合并（“逻辑或”+“或运算”历史作答完整查回且不增加作答次数）；
  - 已提交未批阅作答单独标识为待批阅（不按 0 分计入、不判断改善）；
  - 客观题仅有错误选项无解释或教师确认时保留“错因待确认”；
  - 四类复核改判与证据不足场景闭环（含同分 6/10 仅改错因为输出格式时纯净重算）；
  - 教师端“作业与批阅 → 查看学情”五维画像与双作答核对升级、情绪与动机独立维度加固；
  - 甲/乙/丙三名虚拟学生 20 分制四题全场景自动化测试 + 真实 DeepSeek API 实测 + 前端 `tsc` / `bun test` 校验；
  - 完整交付文档与 Word 版参考文献说明（`docs/参考文献与复用说明.doc`）。
- **是否调用真实模型**：**是**，已使用本地 `.env`（未提交）实测真实 `deepseek-chat` API，完整脱敏输入与输出见 `demos/learnhouse-v2/deliverables/03-demo/week3-profiling-samples.json`。
- **未完成 / 联调待办**：联调阶段待统筹人统一映射教材解析产出的正式知识点编号后，执行一次跨“教材导入 → 出题 → 作答批阅 → 画像 → 推荐补练”的整链联合演示。
- **安全核对**：未提交任何 API 密钥、真实学生资料或本地数据库文件。
