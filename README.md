# 教育智能体

本科毕设原型：历史证据 → 知识点画像 → 练习目标推荐 → 出题与检查 → 作答 → 更新。首轮使用Java_5；教师直接指定知识点也可出题。

## LearnHouse 阶段集成 Demo V2.1

新版学生端、教师端和管理后台位于 [`demos/learnhouse-v2`](demos/learnhouse-v2/README.md)，包含固定版本 LearnHouse 社区源码、自有教育业务扩展、数据设计和验收记录。按[本地运行说明](demos/learnhouse-v2/RUN_LOCAL.md)准备独立数据库与依赖后，在该目录运行 `python scripts/local_demo.py start`。

V2.1 保留登录、发布、作答、批阅、复核及成绩统计。集成包含教师出题的授权复核、本地画像版本库与研究工作台。开启自动推荐后，生效评分保存学生的成绩证据版本，并由已授权的 worker 使用当前版本执行正式 B 推荐。学生在“学习状态与建议”查看结果。[推荐启用方式](demos/learnhouse-v2/README_task3.md#让生效成绩触发推荐) · [画像模块说明](README_RESEARCH_TWO.md)

教师端的 Java 模型出题继续调用仓库根目录的出题入口。新任务默认使用 `numeric-checked-v1`，首稿和最多一次修订使用同一份技能快照。六维审核独立，发布仍由教师复核。 [出题交接说明](demos/learnhouse-v2/deliverables/03-demo/research-generation-handoff.md)

必须保留整个仓库，Demo 会调用根研究模块。两个入口的运行环境和数据不能混用。源码不包含密码、API 密钥或运行数据库；新工作树须自行配置独立环境。当前集成分支为 `integration/demo-v2.1-2026-11-26`；此前 V2 验收记录为历史基线，本轮验证边界以 `06-integration-v21/acceptance.json` 为准。

## 根研究工作台启动（与 LearnHouse Demo 分开）

在仓库根目录运行（当前开发环境为 Python 3.12）：

```powershell
python serve_workbench.py
```

打开 <http://127.0.0.1:8765>。服务使用 Python 标准库，无需安装前端依赖；启动和浏览页面不需要 API 密钥，不会调用模型或运行 Java。按 `Ctrl+C` 停止服务。

**新克隆的仓库不带学生数据和实验结果，页面为空是正常情况。** “已有结果演示”依赖本机已保存的结果，不会自动下载数据或重新生成。付费任务需另行在本地复制 `.env.example` 为 `.env` 并填写配置，再按具体入口核对输入与调用额度。

## 目录导航

| 位置 | 用途 |
| --- | --- |
| 根目录正式入口 | 数据导入、画像、推荐、出题、接收作答及 Java 验证；见下文入口表 |
| `profiling/` | 学习证据、画像、增量更新、模型调用与检查点 |
| `recommendation/` | 推荐上下文、B 推荐、题目使用历史及 A/B 对照 |
| `generation/`、`submissions/` | 出题审核、Java 验证与版本绑定作答接收 |
| `webapp/` | 本地 HTTP 服务与原生网页界面 |
| `config/` | 公共知识目录设计初稿 |
| `tests/` | 工程测试；不代表教学效果验证 |
| `docs/` | 方法说明、可靠运行、来源许可及开发记录 |

`compare_recommendation.py`、`sweep_recommendation.py` 是推荐对照实验入口。`continue_java5_three.py`、`diagnose_api.py` 是绑定特定历史数据、检查点或异常的专用脚本，保留用于追溯，不是首次启动步骤，也不应直接用于新批次。为保留历史恢复关联，暂不移动或批量改写这些脚本。

`runs/`、`artifacts/`、`cache/` 和数据目录仅留在本机，不提交 Git。RSI 原始试验保留在独立研究区；本仓库仅包含选定技能文本及独立失败反馈更新入口，不包含原始题稿或批量实验运行器。

### 后端代码职责

核心流程放在 `profiling/`、`recommendation/`、`generation/` 和 `submissions/`；根目录 CLI 负责参数与任务入口。本地 HTTP 服务调用这些 CLI，保持相同的校验、预算和检查点机制。

| 本地服务文件 | 负责内容 |
| --- | --- |
| `webapp/server.py` | HTTP 路由、请求校验、响应与静态资源 |
| `webapp/service.py` | 统一应用入口，连接下面三个模块 |
| `webapp/artifacts.py` | 已有结果索引、学生归属关联、白名单读取、作答草稿保存 |
| `webapp/commands.py` | 操作与字段定义、请求转 CLI 参数；只构造命令，不执行 |
| `webapp/jobs.py` | 串行任务启动、进程输出收集、日志脱敏和会话状态 |

结果读取不启动任务，草稿保存不等于接收作答。任务状态仅在当前服务会话内保存，持久恢复仍由 CLI 的 SQLite 检查点负责。`webapp/static/` 是现有展示页面，与核心学习流程分开。

### 现有前端代码职责

页面使用浏览器原生 ES modules，从 `app.js` 启动，无打包或依赖安装步骤。通过 `serve_workbench.py` 访问，不直接双击 HTML 文件。

| `webapp/static/` 下的位置 | 负责内容 |
| --- | --- |
| `app.js`、`router.js` | 注册页面、切换栏目、刷新数据与处理过期页面请求 |
| `state.js`、`api.js` | 会话状态、学生筛选、HTTP 请求及结果缓存 |
| `ui.js`、`labels.js` | 公共展示组件、中文标签及状态名称 |
| `pages/` | 学习空间、推荐、画像证据、候选题与审核、知识关系、笔记、管理任务及实验评测 |
| `learning-data.js` | 按学生读取结果，过滤无效画像与测试作答，保留实际题目版本 |
| `job-poller.js` | 可中止的任务轮询 |
| `index.html`、`style.css` | 页面框架、现有样式与响应式布局 |

`static/package.json` 仅声明 JavaScript 模块类型，方便 Node 离线测试，不含运行依赖。静态资源由 `server.py` 显式列出；新增文件需同步资源清单。界面参考同学 Demo 的视觉与栏目，用原生模块实现，不依赖其压缩 React 页面。

## 当前状态

核心命令行链路已实现：画像及增量更新、正式B推荐、出题与六维审核、轻量Java验证、作答接收、题目使用记录、trace与检查点恢复。最后完整离线验证为142项通过（2026-10-30）。真实 API 与小批量 Java 实验另存于本地《项目实验记录》，不随代码仓库分发；上述测试数量是历史记录，不代表最新全套测试已重跑。

目前是小规模、人工复核的原型：没有真实学生使用新题的学习效果证据；模型仍可能误归因；生成题保持`needs_review`及`ready_for_student=false`，不自动交付。新题接收接口已验证，历史回放不等于新题真实反馈。

本地前端使用“知序”学习空间与管理后台，直接读取已有结果。课程资料、智能助教尚未接入，页面显示相应空状态。学习空间与管理后台是本机视图切换。

在管理后台点“实验评测”，或打开 [本机实验评测页](http://127.0.0.1:8765/#experiments)。页面读取仓库同级 `experiments/stage-d-20261118/execution/` 中的评分和题稿归档，展示成对首稿与终稿、四个可展开的案例及技能对照。仅克隆代码时，页面会提示缺少本地归档。

## 数据与配置

- Java_5：5名用户、200条train、50条test；保留原划分、来源和哈希，不将test用于画像。没有可靠时间、独立判题标签或统一知识标签。
- `config/java-basics.json`：31个候选知识点，11条条件先修、23条关联；为有来源的设计初稿，未获教师完整审核，不是完整课程图谱。
- 外部`desc/error_desc`仅存档追溯，不输入画像模型；实际题干和代码结合独立运行观测分析。画像Good/Bad/Unknown不是概率。
- Python标准库实现；无需安装模型框架。Java验证可指定`C:/Program Files/JetBrains/PyCharm 2024.3.4/jbr`，不需改PATH。

本地`.env`参考`.env.example`；不要公开密钥。

| 环节 | 变量 | 当前模型 |
| --- | --- | --- |
| 作答表现提取 | ZZZ_STRONG_MODEL | gpt-5.6-luna（临时） |
| 六维审核 | ZZZ_STRONG_MODEL | gpt-5.6-luna（临时） |
| 画像汇总、推荐、生成与内容修订 | ZZZ_WEAK_MODEL | gpt-5.6-luna |

`ZZZ_MODEL`兼容旧配置及历史实验脚本。正式任务共享调用预算，逐条记录实际模型；混合画像含stage_models。默认单次输出上限1500、超时60秒，实际预算以入口及.env较小值为准；不是人民币费用上限。

2026-11-04按用户要求临时全环节使用Luna，后续新任务生效，旧画像和实验结果不重算、不改标。恢复此前分工时，将本地`.env`的`ZZZ_STRONG_MODEL`改回`gpt-5.6-terra`，其余正式环节保留Luna；不得换模型后续跑同一旧检查点。本次切换前的模型字段保存在`artifacts/luna-diagnostics-20261104/model-switch.json`，不含密钥。

## 正式入口

### 本地前端工作台

在仓库目录执行：

```powershell
python serve_workbench.py
```

用浏览器打开 `http://127.0.0.1:8765`。仅监听本机，不是公开网站或多用户认证服务。无需安装前端依赖；后端使用 Python 标准库。

顶部选择学生；画像、历史作答和任务等相关页面可选择参考画像，默认采用证据最多的可用画像，同数量时按路径稳定选择。“推荐记录”按保存的生成时间排列，未知时间置后，支持搜索、状态筛选和逐条选择；详情包含目标、理由、引用作答及按学生和推荐编号关联的题目。历史推荐页不显示画像切换器。笔记仅按学生保存在当前浏览器。

知识图谱以分组节点呈现公共目录：选择节点突出直接关系，点击连线或右侧关系查看适用场景；虚线箭头为条件先修，实线为关联。支持搜索定位与画布滚动，不提供缩放按钮。分组颜色仅用于导航。学习画像以概览和知识点卡片矩阵展示，支持问题表现、证据不足与暂无观察筛选；卡片上的数字是观察记录数量，不是掌握分数。点击卡片展开侧边详情，再进入原始作答。两页都复用保存结果，不调用模型。

管理后台提供画像、推荐、直接指定目标出题、作答接收和增量更新入口，自动带入当前学生和参考画像。推荐出题使用保存的交接，不混入另一套教师输入。先预览相同输入，勾选确认后才可启动；修改输入需重新预览。API 请求会计费。页面不提供 Java 执行入口，CLI 保留。仅浏览记录不调用模型、不执行 Java。

后台包含管理概览、学生画像、推荐记录、题目管理、作答记录、创建任务与任务中心。概览以当前学生的数据和工作入口为主；题目列表可搜索与筛选状态，审核和历史版本收在详情内。作答记录只展示通过现有隔离规则的真实来源声明记录，可查看代码并带入画像更新。创建任务使用可搜索勾选的知识点列表；任务中心独立展示本次服务会话的执行历史和日志，不再重复显示创建表单。

快捷入口位于推荐记录页（新建推荐）、推荐详情（按此推荐出题）、题目管理（指定目标出题）、最后题目版本详情（录入作答）和画像页（建立/更新画像）。点击只准备表单，不启动任务。表单按后端操作清单标记接入状态；未接入时可查看表单，预览和执行禁用。任务中心可切换本次服务启动以来的任务，查看日志与结果；接收完成后可带入接收记录准备画像更新，测试来源作答不能进入真实画像。

加载时建立一次结果索引，后续读取复用未变化文件的解析数据；修改文件会触发重新校验。新增文件通过“刷新数据”重新发现。浏览器合并同一结果的并发读取，切回已读学生复用内存缓存；刷新清空缓存，旧请求不会回填。缓存只在进程/页面内存中，不额外落盘保存学生数据。

管理员可从生成题创建输入草稿，默认 `test_fixture`；真实学生提交才可声明 `student`，该声明不构成身份认证。草稿保存在 `artifacts/workbench-inputs/`，保存草稿后需显式接收，再单独发起增量更新。候选题只可预览，不自动成为已安排练习；作答按题目版本绑定统计。

本地服务串行启动任务，新结果进入 `runs/workbench-<任务编号>/`。页面任务列表为当前服务会话状态，重启后仍可读取已保存产物；恢复旧任务仍使用原 CLI 和原输入，页面不自动续跑。页面不提供自动发布、自动运行生成代码、自动创建用例或修改旧推断。不要在任务进行中关闭本地服务。运行结束后点击“刷新数据”读取新增结果。

验证说明：本地服务测试使用假执行器；前端离线测试覆盖学生隔离、版本、请求与轮询。浏览器核对真实保存结果，任务写入使用拦截响应验证，不触发模型或 Java。这不代表付费执行或真实学生使用验收。

```powershell
python -m unittest discover -s tests -p test_workbench.py
node --test tests/test_job_poller.cjs tests/test_learning_data.cjs tests/test_frontend.cjs
```

### Java_5全量入库与画像

全量入口为`run_java5_batch.py`，默认仅预览。核对原始文件与既有审计manifest的哈希后，`--import-only`把全部train/test记录写入本批`dataset.sqlite3`；`--execute`只用train生成画像，不运行Java，不推荐或出题。每名学生独立检查点，完成全部训练提取和知识点汇总后才登记画像。原始250条记录与测试集隔离保留，原数据和旧画像不覆盖。

```powershell
python run_java5_batch.py --data-root ../paper-screening/data-audit-20261025/student_sim --output runs/java5-full-20261103
python run_java5_batch.py --data-root ../paper-screening/data-audit-20261025/student_sim --output runs/java5-full-20261103 --import-only
python run_java5_batch.py --data-root ../paper-screening/data-audit-20261025/student_sim --output runs/java5-full-20261103 --execute --max-calls-per-student 142 --batch-max-calls 710
```

第三条是付费执行命令：本次200条训练记录加最多155次知识点汇总，共最多355个逻辑请求；每步最多两次尝试，对应每学生142次、全批710次硬上限。这是2026-11-03用户单独确认的本批额度，不改变旧小样本入口或`.env`的12次上限；不是人民币费用上限，也不代表未来批次自动授权。

恢复需原命令加`--resume`，保留相同输入、实现、配置和额度。任何学生未完整完成即停止后续学生；未知请求不会因恢复重发。`batch-report.json`报告完成情况，子目录保存每学生`profile.json`、`records.json`和SQLite检查点。数据库仅登记完整画像；工作台点击“刷新数据”即可读取这些画像及证据。数据库是本地批次存储，不是多用户服务或共享学生状态。

### 小批量命令行

在本仓库运行，先用`--help`查看参数。模型入口默认预览；加`--execute --output runs/新任务`才调用API。`submit_answer.py`用`--save`保存，Java入口另需批准哈希。

| 命令 | 用途 |
| --- | --- |
| java5_data.py | 只读导入原始数据，输出至不存在的新目录 |
| run_profile.py | 从少量训练作答构建画像 |
| update_profile.py | 追加训练记录或绑定的新题作答，更新相关状态 |
| run_recommendation.py | 正式B，一次模型选择知识点或组合 |
| generate_question.py | 教师目标或正式推荐入口；六维审核、最多一次修订 |
| submit_answer.py | 生成答题模板、核验并接收版本绑定的作答 |
| verify_java.py | 生成题参考代码的人工批准验证 |
| verify_submission.py | 历史或已接收学生代码的人工批准验证 |

画像与推荐示例（均为预览）：

```powershell
python run_profile.py --records artifacts/java5-initial/review-batch.json --student java_u520480375
python run_recommendation.py --student java_u520480375 --scope java.array java.loop --profile runs/java5-key-006/profile.json
python generate_question.py --student java_u520480375 --scope java.array java.loop --targets java.array java.loop --requirement "生成Java入门诊断题"
python generate_question.py --recommendation-run runs/已完成的正式推荐任务
```

006只是单题开发画像，不能当完整学史。正式B区分recommended、insufficient_evidence、failed，只有成功才交接；A/B对照目录不能冒充正式推荐任务。直接出题当前需明确知识点ID，不包含自由文本自动识别目标。

出题输出含题面、参考代码、解析、目标位置、审核及修订版本。`needs_split`需拆题，`rejected`内容未通过，`needs_review`待复核，`failed`为执行失败。命令退出0不代表题目已可交付。

出题、修订和审核提示均禁止原题及只改名词、场景或数值的近重复题，不允许以复习理由豁免。允许继续练习同一知识点或基础算法，但要求任务或关键推理有实质变化；审核模型在六维审核的`student_fit`维度检查重复。对照范围限于实际提供的历史题目，提示约束不等于已经实现全历史语义去重。

出题与六维审核的输出上限默认6000 token（含模型推理），可用`--max-output-tokens`显式调整，不再沿用画像的`ZZZ_MAX_TOKENS`。实际值写入检查点，恢复时必须一致。coverage只列本轮目标，输入、输出等辅助知识不扩大目标集合。B推荐交接的完整证据保存在`request.json`；模型提示保留全部目标相关观察和汇总，但原始题干、代码只展开推荐明确引用的记录，其余保留来源索引。教师直接目标入口仍保留全部相关原始证据。

### 出题技能与独立更新

新建出题任务默认使用 `numeric-checked-v1`：通用规则加上按目标 ID 精确选取的专项规则。首稿与最多一次修订使用同一技能快照，六维审核保持独立。V2 沿用原 CLI 调用即可使用默认技能，无需改变请求格式或新增服务。

CLI 的 `--skill-profile` 可选 `numeric-checked-v1`（默认）、`hasp-text-v1`（样例性质提醒试用）、`modular-v0`、`assistant-v1`、`wiki-v1` 或 `none`；`--skill-library` 可载入候选 JSON，二者互斥。HASP 试用版只增补文字提醒，两轮小试总分持平且仍有样例错误，不包含自动程序检查绑定。

```powershell
python generate_question.py --student research-demo --scope java.string --targets java.string --requirement "生成保留空格的字符串练习" --skill-profile hasp-text-v1
python update_generation_skills.py --generation-run runs/某出题任务 --output runs/skill-update-001
python generate_question.py --student research-demo --scope java.string --targets java.string --requirement "设计一道新练习" --skill-library runs/skill-update-001/candidate-library.json
```

以上默认仅预览。更新读取指定稿的失败审核项，也可按预览给出的模板用 `--feedback` 补充定位到字段的人工或工具反馈；审核漏检时仍可据具体证据提出更新。没有失败反馈不调用模型。显式执行更新最多一个逻辑步骤、两次请求，只允许在原条款锚点后增补，保留父库、差异和候选，不能删除重写原规则或自动覆盖默认。连续更新以实际使用的候选为父库。

技能快照随 `skill-selection.json` 和 `generation.json` 保存。切换技能需新建出题任务，不能接着旧检查点运行。V2 此次使用默认技能；试用版选择和技能更新暂由上述研究 CLI 完成，没有新增 V2 页面按钮。原有付费确认、人工发布和 Java 单独授权保持不变。同稿修订不算跨题 RSI 收益。

### 接收与更新

```powershell
python submit_answer.py --generation-run runs/某出题任务
python submit_answer.py --generation-run runs/某出题任务 --submission answer.json --output runs/新接收任务 --save
python update_profile.py --base-profile runs/基线任务/profile.json --submission-run runs/新接收任务 --output runs/新画像任务
```

首条命令生成含学生、题号和版本哈希的模板。真实提交声明`origin=student`；人工示范保留`test_fixture`，不得进入画像。接收不调用模型、不执行Java，也不改变题目待复核状态。更新需另加`--execute`；历史追加改用`--records`，不得重复追加已有证据。

### Java验证

用例文件是列表，每项含`input`、`expected_output`和独立推导`basis`。不是直接信任模型自给的答案。

```json
[{"input":"1 2\n","expected_output":"3\n","basis":"独立核算1+2=3，输出含换行"}]
```

```powershell
python verify_java.py --generation-run runs/某出题任务 --cases cases.json --java-home "C:/Program Files/JetBrains/PyCharm 2024.3.4/jbr"
python verify_submission.py --submission-run runs/某接收任务 --cases cases.json --java-home "C:/Program Files/JetBrains/PyCharm 2024.3.4/jbr"
```

默认打印审阅包；逐份审阅并获得具体代码执行授权后，再加`--execute --approve-sha256 <完整哈希> --output runs/新验证任务`。源码、用例、工具或限制变化须重新批准。历史学生记录用`--records`并按需指定`--record-id`。

轻量执行不是文件/网络沙箱，不用于无人值守任意代码。限制为编译20秒、单例3秒、输出64KiB、堆128MiB、元空间64MiB、最多20例；首次失败停止，未执行不算失败。CRLF归一后精确比较，不支持任意合法答案判题。

保存approval.json、verification.json和SQLite/trace；完成恢复不重跑，未知执行不自动重启。临时Java源码/class自动清理，证据不删除。参考答案验证不能当学生表现。

画像入口加`--verification-run <学生验证任务>`（可重复）附加绑定结果。模型仅接收全通过摘要，或失败数量及失败输入、预期/实际输出与异常；完整日志保留。有限通过不证明全面正确或掌握。

### 题目使用记录

`run_recommendation.py`和教师出题可加`--usage-history <清单>`。路径相对清单文件，清单仅覆盖列出的同学生任务，由调用方添加新记录。

```json
{
  "schema": "question-usage-sources-v1",
  "student_id": "java_u520480375",
  "generation_runs": ["../../runs/generation-chain-001"],
  "submission_runs": [],
  "verification_runs": []
}
```

本地实验区有`artifacts/usage-history/java_u520480375.json`示例（不随仓库分发）；新使用者可按上面的结构创建自己的清单。接收真实作答后列入submission_runs；verification_runs只能放匹配提交的学生验证任务。重复路径去重，错学生、错版本、篡改及fixture拒绝。

模型读取相关公开题面、收到的作答记录、已有模型观察及精简运行结果；不据此自动更新画像。生成不等于已交付，未收到作答不等于未做。推荐到出题继承同一快照，不另换清单；未提供清单时预览会明确显示。

## 离线评测

`evaluate_saved.py` 读取保存的案例和核对记录。从 `education-agent` 目录运行以下命令。报告目录须为新目录。

```powershell
python -B evaluate_saved.py prepare --cases ../outputs/evaluation-stage-b-20261118/cases.json --case G02 --view G02-review-v2 --output G02-review-packet.json
python -B evaluate_saved.py report --cases ../outputs/evaluation-stage-b-20261118/cases.json --references ../outputs/evaluation-stage-b-20261118/references.json --findings ../outputs/evaluation-stage-c-20261118/G02-findings.json --source-root .. --output-dir G02-report
```

`prepare` 输出所选视图、可阅材料和案例包指纹。`report` 校验文件出处、题目版本及发现引用，并生成 `evaluation.json` 和 `evaluation.md`。对其他案例可参考 G02 示例填写 `set_id`、`case_id`、`view_ids`、`assessment_source` 和 `findings`。每条发现填写 `finding_id`、`view_id`、`material_id`、材料内的 JSON Pointer `location`、`verdict` 和 `basis`。可照抄任务包的 `cases_sha256` 以绑定所评案例版本。修订及审核对照可选，用发现 ID 引用前后证据。

语义判断来自填写的核对记录。报告和评阅包可能含本地学生材料或其来源，应留在本地研究目录。

阶段 D 的成对评分使用已保存的盲评结论和样例复算记录。从本仓库目录执行以下命令，标准输出为 JSON，含逐题分数、可比分母、百分点差和相对变化。主分按已核项有无确定缺陷计 0 或 100，样例答案与覆盖情况各计一个诊断分。

```powershell
python -B evaluate_saved.py score --execution ../experiments/stage-d-20261118/execution
```

## 恢复与验证

`--status/--trace --output <任务>`只读；`--resume`必须沿用原输入、模型、实现和预算。SQLite是权威状态，trace.json可能落后。已成功步骤复用，收到的响应本地重放，结果未知不自动重发；同一步最多两次尝试，恢复不重置限额。详见[恢复与排查](docs/reliable-runs.md)。

```powershell
$env:LOCAL_JAVA_TEST_HOME="C:/Program Files/JetBrains/PyCharm 2024.3.4/jbr"
python -m unittest discover -s tests
```

测试使用临时假模型和受控固定程序，不调用付费API。工程测试通过不等于内容准确率或学习效果。

## 文档与剩余工作

- [当前方案与验收边界](docs/recommendation-plan.md)：含六维审核标准、接口语义和剩余事项。
- [复用与许可登记](docs/reference-code.md)：保留上游来源、版本及MIT声明；不称论文复现。
- 本地《目前进展.docx》与《项目实验记录.docx》：分别记录方法进展和实验事实，位于仓库外的 `outputs/paper-workflows-20261012/`，不随 Git 仓库分发。

当前可在本地浏览已保存的系统结果；技能进化四方案试验已在独立实验区完成，尚未成为正式出题流程。后续研究选择以最新实验材料为准，早期计划中的“尚未开展”只描述当时状态。旧归因纠错、自动用例、Docker、真实教学试验不属于当前必须补齐的模块。

## 分享与许可

仓库只包含代码、配置模板、测试和说明；不包含密钥、原始学生数据、模型响应、检查点和运行日志。代码可见不等于已授予任意再分发许可：自有部分暂未选定开源许可证；第三方提示词的 MIT 声明保留于 `profiling/LICENSE`，适用范围见 [复用登记](docs/reference-code.md)。

## 任务三 · 基于动态画像的自适应推荐

### V2.1 阶段边界

默认 Demo 显示课程规则建议。配置可信产物目录且存在有效研究画像后，学生仍可按本人版本手动登记任务。此外可用 `--follow-grades` 处理新生效成绩，无需学生再次登记。学生可以查看、取消本人任务或在符合条件时恢复已封存结果。[推荐任务说明](demos/learnhouse-v2/README_task3.md)

推荐练习资格已纳入普通作答、有效补交/订正授权和可继续草稿；返回 `start_option` 指定本次可用的授权。截止时间、配额、撤权和提交仍由服务端/数据库再次验证。已有无效草稿会被当前开始作答接口复用，推荐映射因此不会把它作为可作答练习返回；修复旧草稿或转换授权不属于本轮范围。

下表保留原推荐分支的实现及历史验收记录；不能视为 V2.1 合并版本已经重新完成数据库、浏览器和真实模型验收。V2.1 离线回归命令见下文，最终集成验收另行记录。

### 实现与验收状态

| 步骤 | 当前实现 | 验收状态 |
| --- | --- | --- |
| 1. 适配器基线 | 合并仓库内可定位四个研究 CLI | 隔离样例的真实子进程预览通过 |
| 2. 画像输入 | 校验机构、课程、学生、完整画像、版本和快照哈希 | 合成输入通过；日常 Demo 的完整研究画像仍需画像组提供 |
| 3. 知识目标映射 | 只返回当前学生可访问且仍可作答的已发布练习 | 本机真实登录映射检查通过 |
| 4. 结果导入 | 同一事务保存决策、理由、业务证据与资源关联；重复导入返回同一回执，失败回滚。研究内容四通过 `recommendation.imported.B.v1` 取得版本关联 | 本机临时 PostgreSQL 隔离验收通过，使用合成回答和测试身份；真实登录的映射失效检查亦已通过 |
| 5. 学生端与共享前端 | 展示 B 理由、知识目标、画像版本、来源和当前允许展示的引用摘要；打开与开始作答前复核版本化入口 | React DOM 模拟通过正常点击、撤回、无资源、证据不足和画像失效五种场景；真实浏览器待验收 |



### 最终文件清单
| 仓库相对路径 | 职责 |
| --- | --- |
| [demos/learnhouse-v2/integration/research_adapter.py](demos/learnhouse-v2/integration/research_adapter.py) | 定位合并仓库的研究 CLI 和解释器 |
| [demos/learnhouse-v2/integration/recommendation_input.py](demos/learnhouse-v2/integration/recommendation_input.py) | 冻结画像快照，核对版本及 B 报告上下文 |
| [demos/learnhouse-v2/integration/tests/test_recommendation_input.py](demos/learnhouse-v2/integration/tests/test_recommendation_input.py) | 画像接收、拒绝、哈希与目标查询测试 |
| [demos/learnhouse-v2/integration/tests/test_recommendation_availability.py](demos/learnhouse-v2/integration/tests/test_recommendation_availability.py) | V2.1 作答授权、草稿续写和推荐执行门禁离线回归 |
| [demos/learnhouse-v2/integration/recommendation_artifact.py](demos/learnhouse-v2/integration/recommendation_artifact.py) | 读取可信适配器产物并复核报告哈希 |
| [demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/recommendation_mapping.py](demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/recommendation_mapping.py) | 按知识目标、发布版本、作业和学生权限匹配练习 |
| [demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/recommendation_import.py](demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/recommendation_import.py) | 自动执行可用性门禁、既有任务事务导入、历史交接和失效复核 |
| [demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/business.py](demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/business.py) | 按当前画像读取课程规则建议 |
| [demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/business_routes.py](demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/business_routes.py) | 提供映射、导入、列表与版本化访问接口 |
| [demos/learnhouse-v2/scripts/run_v2_api.py](demos/learnhouse-v2/scripts/run_v2_api.py) | 启动业务 API 并加载研究校验模块 |
| [demos/learnhouse-v2/scripts/test_v2_demo.py](demos/learnhouse-v2/scripts/test_v2_demo.py) | 在教学业务流程中验证练习映射 |
| [demos/learnhouse-v2/scripts/check_recommendation_mapping.py](demos/learnhouse-v2/scripts/check_recommendation_mapping.py) | 真实学生会话下验证映射、权限与版本 |
| [demos/learnhouse-v2/scripts/check_recommendation_invalidation.py](demos/learnhouse-v2/scripts/check_recommendation_invalidation.py) | 验证改分、班级撤权和资源撤回后的旧入口 |
| [demos/learnhouse-v2/scripts/check_recommendation_import.py](demos/learnhouse-v2/scripts/check_recommendation_import.py) | 在临时 PostgreSQL 中验收正式 B 导入 |
| [demos/learnhouse-v2/integration/tests/recommendation_import/seed.sql](demos/learnhouse-v2/integration/tests/recommendation_import/seed.sql) | 隔离验收专用合成数据，由脚本加载 |
| [demos/learnhouse-v2/upstream/learnhouse/apps/web/components/education/EducationApp.tsx](demos/learnhouse-v2/upstream/learnhouse/apps/web/components/education/EducationApp.tsx) | 显示推荐理由、画像版本、获准证据摘要与练习入口 |
| [demos/learnhouse-v2/upstream/learnhouse/apps/web/components/education/api.ts](demos/learnhouse-v2/upstream/learnhouse/apps/web/components/education/api.ts) | 共享接口客户端、来源标签与失效提示 |
#### 0. V2.1 离线回归

以下命令均从仓库根目录运行。只用标准库和临时替身，不连接数据库、不调用模型、不执行学生代码：

```bash
python3.10 -B -m unittest discover -s demos/learnhouse-v2/integration/tests -p 'test_recommendation_*.py' -v
```

覆盖画像输入、作答窗口与授权配额、默认配置拒绝新任务、已有任务回执和配置后的 worker 生命周期。包含临时 PostgreSQL 的复测依赖见 [推荐任务说明](demos/learnhouse-v2/README_task3.md)。

#### 1. 验证练习映射与失效

在已运行的合成 Demo 上执行。第一条为只读检查；出现 `SKIP` 表示缺少匹配练习。第二条会创建本次测试作业与成绩、临时调整测试学生的班级资格并撤回测试资源。

```bash
python3 -B demos/learnhouse-v2/scripts/check_recommendation_mapping.py
python3 -B demos/learnhouse-v2/scripts/check_recommendation_invalidation.py
```

通过时两条命令均输出 `OK`。在第二条命令打印的 `.runtime/invalidation-*.json` 中核对 `completed: true`、`failed: 0`。旧映射入口在画像更新、班级撤权和资源撤回后应分别返回 409、403、404。

#### 2. 验证正式 B 导入

```bash
uv run --no-project --isolated --python 3.12 \
  --with pgserver==0.1.4 --with 'psycopg[binary]==3.3.9' \
  --with sqlalchemy==2.0.58 --with sqlmodel==0.0.50 --with jsonschema \
  --with fastapi==0.141.1 --with httpx==0.28.1 \
  python -B demos/learnhouse-v2/scripts/check_recommendation_import.py
```

末行应显示“OK 正式 B 导入与失效的隔离验收通过”。V2.1 中脚本先断言公共任务注册接口返回 503，再仅在它自建的临时数据库内创建导入测试任务；该数据准备不提供给普通用户，也不能作为生产调度实现。脚本创建临时数据库，覆盖报告篡改、事务回滚、重复导入、版本替换、撤权及历史保留。日常 Demo 的学生账号不会因此获得测试推荐。
