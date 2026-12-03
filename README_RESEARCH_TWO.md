# 研究内容二：基于实时学情与动态行为序列的学生画像

## 1. 模块定位与核心功能
本模块负责教育智能体系统中的**研究内容二**，核心功能是**“根据真实学习事件与多源证据，生成、持久化、失效重建并向上下游输出可追溯的学生画像”**。

### 核心特性
1. **真实事件接入与来源隔离（Real Event Ingestion）**：
   - 支持直接接入 LearnHouse V2 领域事件（提交接收 `submission.accepted`、规则评分/教师生效 `grade.effective`、教师改分 `grade.corrected`、复核请求/裁决 `review.requested`/`review.resolved`、权限或笔记同意撤权 `access.revoked`/`consent.revoked`）以及本地工作台提交回执 `submission-receipt-v1`。
   - 严格区分题型类别（`code_submission`、`boolean_choice`、`teacher_grade`），**绝不将客观题或教师评分伪造为 Java 代码执行**；默认硬性拦截 `simulated` / `test_fixture` 混入真实学生学习链路。
2. **画像版本链持久化与并发控制（Profile Version Persistence）**：
   - 采用“统一存储接口（`ProfileStoreProtocol`）+ 双后端适配”设计：
     - **SQLite 默认可运行仓库（`SQLiteProfileVersionStore`）**：零外部数据库依赖，方便研究三（推荐 C）与研究四（评估 D）直接本地测试与联调；
     - **V2 PostgreSQL `ea` 桥接层（`demos/learnhouse-v2/integration/profiling_bridge.py`）**：与 `ea.evidence_event`、`ea.profile_version` 数据库表结构和 `ea.validate_profile()` 触发器规则保持 1:1 对齐。
   - 强约束支持：版本号单调递增链表（`previous_version_id`）、唯一有效指针 `is_current=1`、基于 `(trigger_event_key, method_version)` 的幂等去重、基于 `expected_version` 的乐观锁 CAS 防并发覆盖，以及 `partial` 失败不切指针保护。
3. **改分与撤权失效重建（Invalidate & Rebuild）**：
   - 当发生教师改分或撤权时，先显式失效当前画像版本（保留不可变失效审计）并即时阻断下游推荐，随后仅基于纯净有效证据全集显式重建后继版本。
4. **动态行为时序轨迹（Dynamic Sequence Modeling）**：
   - 捕捉学生的连续行为时序（阅读、草稿、耗时、试错、订正），推断知识点定性演变趋势（`improving`/`regressing`/`stable`/`fluctuating`），绝无虚假概率。
5. **上下游交接与权限控制**：
   - 向**自适应学习推荐（模块 C）**交付带版本指纹的有效画像（支持从内存对象或 `ProfileVersionStore` 直接读取，失效时自动阻断推题）；
   - 向**序列教学质量评估（模块 D）**交付带来源哈希的有效证据引用与版本链路；
   - 为**学生端 S08（我的学习状态）**与**教师端 T11（班级学情）**提供脱敏且遵循 P15 权限的视图数据。

---

## 2. 代码与测试文件清单

### A. 核心实现代码文件
* `profiling/events.py`：统一学习事件契约，定义 `LearningEvent`、`create_learning_event()`、8 种核心事件类型及范围过滤。
* `profiling/evidence.py`：扩展多源证据模型，提供 `create_evidence_packet()`、多题型 `evidence_kind`、有效评分 `effective_grade`、生命周期状态 `lifecycle_status` 及作废函数 `invalidate_evidence()`。
* `profiling/ingestion.py` **[新增]**：真实学习事件摄入与标准化网关，提供 `ingest_v2_domain_event()`、`ingest_submission_receipt()` 及 `ea` 状态枚举/触发类型双向映射（`to_ea_state()` / `from_ea_state()` / `to_ea_trigger_type()`）。
* `profiling/version_store.py` **[新增]**：定义 `ProfileStoreProtocol` 统一存储协议并实现 `SQLiteProfileVersionStore`，落地不可变版本链、幂等防重放、CAS 版本冲突检测（`VersionConflictError`）与 `real` 来源防混杂校验（`ProvenanceIsolationError`）。
* `profiling/pipeline.py` **[新增]**：事件驱动持久化闭环引擎 `ProfileEventPipeline`，负责协调事件摄入、证据落库、增量更新/无模型确定性投影、改分撤权失效及纯净重建。
* `profiling/reconstruction.py`：画像失效与显式重建算法，实现 `invalidate_profile()`、`rebuild_profile()`、`reconstruct_profile()`。
* `profiling/sequence.py`：动态行为序列规范与轨迹评估器，包含 Schema `dynamic-learning-sequence-input-v1` / `output-v1` 及 `compute_sequence_trajectories()`。
* `profiling/synthetic_sequence.py`：3 种典型教学时序场景生成器，显式打标 `synthetic_demo_data`。
* `profiling/adapter.py` **[增强]**：上下游交付与页面适配层，新增直接面向持久化仓库的 `export_profile_for_recommendation_from_store()`、`export_evidence_for_evaluation_from_store()`、`get_learning_state_for_s08_from_store()`、`get_class_learning_summary_for_t11_from_store()`。
* `profiling/__init__.py`：通过惰性加载机制对外导出核心 API 与持久化接口，避免循环导入。
* `demos/learnhouse-v2/integration/profiling_bridge.py` **[新增]**：V2 PostgreSQL `ea` 桥接适配器，实现 `ea` 业务行到标准领域事件的构造与参数化持久化写入。

### B. 独立 CLI 命令行入口
* `manage_profile_store.py` **[新增]**：持久化仓库命令行管理工具，支持 `--event-file` 摄入真实事件、`--history` 查看完整版本谱系及 `--rebuild` 显式重建。
* `reconstruct_profile.py`：显式画像重建命令行工具，支持 `--base-profile`、`--revoke-record-id`、`--reason` 与预览/执行模式。
* `run_sequence.py`：时序分析与生成命令行工具，支持 `--generate-synthetic` 与 `--sequence-file` 轨迹解析。
* `webapp/commands.py`：将 `reconstruct`、`sequence` 与 `profile_store` 注册进本地 Web 工作台调度元数据。

### C. 自动化测试文件
* `tests/test_profile_persistence.py` **[新增]**：覆盖真实事件摄入、来源隔离、非代码题型诚实处理、SQLite 版本链持久性、幂等重放、CAS 冲突、`partial` 失败保护、改分撤权全闭环阻断推荐及 V2 `ea` 离线桥接验证（10 项测试）。
* `tests/test_research_two.py`：研究二基础契约、失效重建、时序轨迹推断及适配器测试套件（11 项测试）。

### D. 数据与契约规范文档
* `docs/research-content-2-contract.md`：详细的接口字段定义、真实事件接入与版本链持久化 Schema 规范、上下游交接契约与验收记录。
* `README_RESEARCH_TWO.md`：本说明文档。

---

## 3. 运行与测试说明

### 3.1 运行研究二全部专项测试（无模型消耗）
在项目根目录运行：
```bash
python -m unittest tests.test_profile_persistence tests.test_research_two -v
```
**预期输出**：
```text
Ran 21 tests in <1s

OK
```

### 3.2 运行系统基线回归测试（全部 23 个跟踪测试模块）
在项目根目录运行（PowerShell 示例）：
```powershell
$env:PYTHONPATH='.;tests'
python -m unittest test_api_client test_business_cache test_current_contract test_generation test_java5_batch test_java5_continue test_java5_data test_local_java test_model_routing test_profile_persistence test_profile_update test_question_usage test_recommendation test_recommendation_comparison test_recommendation_runner test_recommendation_sweep test_relation_review test_reliable_runs test_research_two test_student_execution test_student_profile test_submissions test_workbench
```
**实测结果**：
```text
Ran 197 tests in ~23s

OK (skipped=1)
```

### 3.3 命令行接入真实事件与查询版本链
1. 将一条真实学习事件 JSON 摄入持久化仓库并生成/更新画像版本（默认无模型消耗、执行确定性投影）：
   ```bash
   python manage_profile_store.py --db "runs/profile_store.sqlite3" --course "java_basics" --student "stu_01" --event-file "path/to/event.json"
   ```
2. 查询学生当前有效画像版本与完整不可变版本谱系：
   ```bash
   python manage_profile_store.py --db "runs/profile_store.sqlite3" --course "java_basics" --student "stu_01" --history
   ```
3. 从仓库有效证据显式触发重建新版本：
   ```bash
   python manage_profile_store.py --db "runs/profile_store.sqlite3" --course "java_basics" --student "stu_01" --rebuild --reason "教师复核改分重建"
   ```

### 3.4 命令行运行动态时序生成与单次重建预览
1. 生成 3 组标准合成时序数据集：
   ```bash
   python run_sequence.py --generate-synthetic
   ```
   产物输出至：`runs/synthetic-sequences/`
2. 分析场景一（常规递进掌握）并输出轨迹报告：
   ```bash
   python run_sequence.py --sequence-file "runs/synthetic-sequences/scenario_1_seq_synth_prog_student_synth_01.json" --output "runs/test_seq_out.json"
   ```
3. 安全预览单份画像文件改分失效重建：
   ```bash
   python reconstruct_profile.py --base-profile "runs/sample_base_profile.json" --revoke-record-id "e1" --reason "T10教师改分作废"
   ```

---

## 4. 模块交付与下游对接规范

### 4.1 对接接口摘要
* **自适应学习推荐（模块 C - 盛瑞轩）**：
  * 持久化直连接口：`export_profile_for_recommendation_from_store(store, student_id, course_id, org_id='default')`
  * 内存快照接口：`export_profile_for_recommendation(profile, student_id, course_id)`
  * 交付保障：画像失效时（`status == 'invalidated'` 或 `is_active == false`）自动阻断推荐推题，向 C 端返回失效原因；有效时下发完整 `version_id`、`version`、`profile_sha256`、`provenance` 与知识点状态摘要。
* **序列教学质量评估（模块 D）**：
  * 持久化直连接口：`export_evidence_for_evaluation_from_store(store, student_id, course_id, org_id='default')`
  * 交付保障：仅下发当前处于 `active` 状态的证据列表与来源哈希引用，附带不可变版本计数与最新状态。
* **前端展示页面（S08 / T11）**：
  * S08（我的学习状态）：`get_learning_state_for_s08_from_store()` 输出当前有效版本号、方法模式、知识点定性状态（良好/需巩固/待评估/无观察）与脱敏证据抽屉数据。
  * T11（班级学情与学生详情）：`get_class_learning_summary_for_t11_from_store()` 严格执行班级成员与 P15 权限边界隔离。

### 4.2 核心验收标准达成核对
1. **旧画像不被覆盖，失效结果不能作为当前有效结果**：
   * 数据库唯一约束与 CAS 机制保障每次更新/重建仅追加新节点（`version = prev + 1`），原节点顺次置为 `superseded` 或 `invalidated`；
   * 改分或撤权后当前有效指针 `is_current=1` 立即清零并记录不可变失效审计，重建完成前下游推荐一律被阻断；更新途中的 `partial` 异常绝不切换指针。
2. **未知状态不能伪造成掌握概率，模拟数据不能进入真实证据集**：
   * 无模型推断或非代码题型坚守 `unknown` 状态与确定性事实摘要，绝不生成未经验证的百分比；
   * 事件摄入网关与持久化存储层双重拦截 `simulated` / `test_fixture` 混入 `real` 画像版本。
