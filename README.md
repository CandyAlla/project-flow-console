# DevConductor

> **AI 开发指挥台 · 从需求到可信提交**

> [本机部署指南与目录选择策略](docs/local-deployment.md) · [Codex 连接配置](docs/codex-connections.md) · [经验库与共享 Memory Hub](docs/memory-hub.md) · [更新日志](CHANGELOG.md)

当前已发布版本：[v2.7.0](https://github.com/CandyAlla/project-flow-console/tree/v2.7.0)（2026-10-08）。文中标注“未发布”的内容为开发中的功能说明，不包含在该版本中。

DevConductor 是一个运行在本机的、多项目 AI 开发指挥台。

**未发布 · [统一交付工作台](docs/unified-delivery.md)**　从首页查看跨项目待办，在新任务选择只分析、交给 AI 开发或接入已有成果。在版本清单核对共同交付、候选提交、实装包、验收和发布反馈。切换前请阅读[离线恢复操作](docs/delivery-recovery.md)。

它通过 Project Profile 适配不同 Git 项目，把下面这些原本散落在对话、终端和文档里的步骤，收拢成一条可恢复、可人工审批的工作流：

> 需求输入 → 只读核实与确认 → 轻量执行单或完整 Plan → Git Worktree → 快速修改或标准执行 → 独立 Review → 人工验收或 Commit → Bug 返修 → 提炼本次经验

飞书 / Lark 链接，以及选择正文导入或附件必读的其他链接，先在讨论页准备文档材料；满足正文覆盖和附件策略后，再开始或恢复讨论。

每条任务还提供独立的 **Ask · 只读问答** 模块，可以随时询问当前实现、状态来源、相关文件和修改影响；Ask 不属于流程阶段，不会修改文件或改变任务状态。

控制台支持多个需求并行排队、任务切换、归档与恢复，也支持接入已经存在的需求文档、Plan 和 Worktree。

**未发布 · 处理执行受阻**　服务空闲后重启加载更新。

- 讨论报告因改写规则被拦截时，符合恢复条件的任务会显示「核对原规则」。比较差异后，可选择「保留原规则并恢复讨论」。系统在本地重新校验本轮报告，保留未决问题和检查要求。确实需要改规则时，可补充依据并继续讨论。
- 启用子模块初始化的项目在创建或重试工作树时，优先从本地检出任务锁定的提交。缺少提交时再非交互拉取。超时会保留工作树，可核对凭据、网络或本地改动后重试。
- 版本队列显示等待原因、时长及对应前置任务。前置任务需要处理或下游等待满 30 分钟时，队列会集中提醒，并标明直接受影响的需求数。提醒不会跳过依赖或审批。

**未发布：全局设置。** 两个工作台顶部的「全局设置」（`/settings`）可修改各连接默认模型、推理强度、新任务处理方式和默认手动执行方式，所有项目共用；已有任务和草稿保留原选择。首次更新需在服务空闲后重启，之后保存设置无需重启。详见 [设置说明](docs/codex-connections.md#全局设置页面)。

每条任务还可单独选择 **提交后真机自动验收**：实施与检查完成后先 Commit，由你打包、安装，再在 Android / iOS 上自动逐条测试并复核异常。测试包来源可直接填写 FIR 分发链接，无需 Jenkins 构建链接。默认仍为提交前人工验收；手机操作默认 Appium，可选 Mobile MCP 并保留 LogViewer。设备环境、可选方式配置、证据边界和首轮真机验证见 [使用说明](docs/device-acceptance.md)。

**未发布：Mac 自动休眠保护。** 服务运行期间，执行、排队或等待回答／审批／验收的任务自动阻止系统因空闲休眠；已完成、归档或空草稿不保活。覆盖多项目工作台、单项目服务及版本分析／托管等待，每 5 秒更新，最后一项结束或服务关闭后释放。屏幕仍可熄灭，不阻止合盖和手动睡眠，也不修改系统电源设置。首次更新需重启服务；运行中任务应完成后再重启。

### 未发布 · 执行耗时与回归诊断

服务空闲后重启加载。CLI 和 App Server 按事件合并保存，命令开始与结束分别取证。新检查点按轮次保存一份相同内容的回执，兼容读取旧格式。复核只在同一次判断内复用已解析的记录，原审核、人工验收和提交条件保持不变。

在控制台目录运行以下命令。第一条读取单个任务的耗时，第二条可单独检查 JamBus 候选目录。使用自定义 `PROJECT_FLOW_RUNTIME_BASE` 时，请替换默认的 `.runtime`。

```sh
python3 -B run_observation.py ".runtime/<项目ID>/tasks/<任务ID>/run-timing.jsonl"
python3 -B scripts/jambus_regression.py --worktree "<JamBus 工作树>"
```

- 耗时按连接与调用结果分组，列出中位数、P95、最大值和缺失数。起点为本地收到最后一条非进度回复。分别统计至调用返回、同一作业的下一次启动、末轮作业落盘。CLI 以本机进程启动为准，App Server 以收到启动响应为准。缺少服务端时间时保留空值。失败、取消、缺失结束或保存记录单列。命令时间明细上限为每轮 2,000 个事件，超出部分保留计数。
- 任务目录的 `.candidate-snapshots` 记录实施前后、审核和复核前可取得的版本。未变文件依赖原 Git 提交仍可读，变动和已声明依赖按内容存储。输入漂移、敏感内容、不可安全读取或超过采集上限时标为未知。快照包含项目内容，请留在本机任务目录。
- JamBus 在审核前自动对快照做七项静态回归，结果保存在同目录的 `jambus-regression-<调用ID>.json`。覆盖首装分组、隔日升级、跨日保存、首页补写、首装双写失败、激励关闭延迟及失焦关闭后的重启。R19 按候选方案区分重启保留剩余时间和重启清零，方案或源码无法识别时保留未知。单独检查的退出码 0 表示模型样例通过，1 表示存在失败，2 表示无明确失败但有未知项。源码结构变化时须复核模型。报告仅供排查，不执行候选脚本、Unity 或设备测试，不参与放行。

### 第三批 · 历史回放与旁路核验

CLI 和 App Server 在原流程之外记录本轮事件。**任务推进、复核拒收、人工验收、提交及放行仍只由原控制器决定。** 旁路不调用模型、不执行历史命令、不改任务状态、不发通知，也不派发或恢复作业。无需迁移旧任务。项目服务下次正常启动后默认采集新调用，启动前设置 `PROJECT_FLOW_SHADOW=0` 可关闭采集。

```sh
python3 -B scripts/shadow_replay.py replay --report /tmp/jambus-shadow-replay.json
python3 -B scripts/shadow_replay.py inspect --tasks .runtime/jambus/tasks
```

- `replay` 只读本机 `Diagnostics/WeeklyCallStudy-20261223`、同批的 `WeeklyReplay`、`WeeklyCounterfactual` 和 JamBus 任务目录。可用 `--study`、`--tasks` 指定对应目录。历史资料未随代码分发，缺少源清单或校验失败时停止。正序、逆序、乱序重复分别重建临时 SQLite 日志，逐轮比对命令两端、回执、检查点、发现、处理记录和拒收。运行完删除临时库。`--report` 仅新建脱敏 JSON 文件。
- 每个任务的 `.shadow-verification/evidence.sqlite3` 单独记录命令、输出、文件和上下文的摘要，保留冲突版本。每次核验固定一个日志前缀，按任务轮转，共用运行目录中的 4 个只读核验槽。结果只对该前缀有效。迟到事件使旧结果失效，下次新调用可重新核验未完成的诊断。故障或缺件保留为待核，不改原有执行行为。
- `inspect` 对照原计时、任务状态、拒收记录与本地回执。退出码 1 表示冲突、采集丢失或日志异常，2 表示无样本、待核或证据不全。历史回放退出码 0 只代表留存的样本在三次重放中一致且负例被识别。查看 `archivedDifferences` 了解与旧汇总的不同，`observed` 是有取消和拒收记录修正的回执结论。两种模式都没有放行权限。
- `queueMs`、`readVerifyMs` 与 `verifyMs` 是诊断开销。离线分组并发会同时读取最多四条任务的日志。`replyToRunnerReturnMs` 仅计最后回复到调用返回。真实收尾耗时、持久化及下一轮启动须用前述计时分别核对，不能用离线速度代替。没有来源总数时，不推断源头一定没有漏发。

### 未发布 · 收尾性能与审核试算

在任务详情的状态记录附近展开“实时收尾耗时与超时原因”。展开时每 5 秒读取该任务的旁路记录，收起后停止。要合并观察多个项目，可在控制台目录运行以下命令。默认读取 JamBus 和 Pawdoku，也可重复传入 `--tasks`。

```sh
python3 -B run_performance.py --watch 5
python3 -B run_performance.py --json
python3 -B run_performance.py --tasks .runtime/jambus/tasks --json
```

- CLI 独立读入，队列上限 256 项，满时等候。App Server 复用原通知队列。两者都在解析前记本机读到消息的时间，过滤其他线程、轮次和进度消息。源文件、Git 状态和依赖由原控制器逐个事件取证。命令开始与结束各读一次，允许同一事件内的独立只读操作并行。小文件的批量 Git 结果按路径、内容及文件身份复核，失败或改变沿用原有的证据处理规则。排队期间的现场仍可能改变，无法据此还原提供方当时的原子快照。
- `replyToReady` 从本地收到最终回复算起。原控制器保存同作业下一次调用的接收决定，或保存末轮作业终态后，旁路将状态和证据摘要一起核验。写入 SQLite 的本地通知只供重新读取，绑定本轮、作业和证据版本，不发送消息、不授予执行权。提交成功后才取结束时间。缺件、冲突、迟到、跨进程时钟不明、通知已保存但计时中断都会显式保留，重放不能补造完成时间。
- `last100` 取最近 100 次正常完成调用，缺计时仍占名额。按实测本地收尾统计中位数、P95、最大值和超过 30 秒的编号。P95 目标 20 秒，单次上限 30 秒。失败、暂停、取消、拒收和待核单列。逐轮的 `phasesMs` 分解等待区间，`slow` 给出最长区间或当前待核原因。`tailSpansMs` 可进一步定位回复后的指纹、依赖、锁及落盘耗时，这些操作可能重叠。CPU 计时分别覆盖执行器线程和核验线程，不含 Git 子进程。磁盘值为诊断库和相关文件的当前占用。
- 提供方回复时间只采用明确标注的毫秒时间戳，缺失时 `providerToReady` 保持空值。轮次结束时间另列。只将同一作业明确衔接的轮次计入自动交接，以 CLI 的 `turn.started` 或 App Server 的启动响应为准。准备、启动、首个文本增量和排队分别计时。原有人工及外部等待记录继续保留。即使本地时间在预算内，也须另核两种连接、并发压力、证据完整性和实际审核结果。

审核简化仅提供离线试算。两项命令依赖本地历史档案，均不会创建任务、调用模型或调整正式 Review。可选的 `--plan-html` 读取优化方案中的盲试表，`--output` 只新建结果文件。

```sh
python3 -B -m scripts.review_trial --night-repeat-ms 222340
python3 -B -m scripts.review_trial_cases --plan-html "<本机优化方案.html>" --output "<新建的试算文件.json>"
```

第一项逐轮核对原回执、拒收、旧问题、返修与定向复查，白天只计算当前功能及依赖，P0/P1 立即返修，P2/P3 留档。提交链、技术核证和取消单列。夜间按一次合并独审计价，次日返修另列。默认收尾预算为 30 秒，`222340` 毫秒来自方案中另一轮夜审估计，省略该参数可仅用留存的 W 计时。W 与假设的白天版本不同。

第二项区分历史 P1 定向复现、盲审、人工注入的崩溃／坏档／无法继续和正常对照。新故障试算还覆盖跨功能、依赖缺失、修复后复发、版本不一致和缺少独立授权。未执行的场景和同版核验缺口保留。脚本通过只说明预设对照符合预期，无法据此减少正式审核或批准发布。

### 阻塞复核与审核质量验证

以下命令在控制台目录离线运行，结果路径须为新文件。它们不派发作业、不调用模型，也不写入真实旁路。历史试算依赖本机的原始档案，换版本或缺件时请保留报错，避免混用不同版本的结果。

```sh
python3 -B -m scripts.recheck_trial --output "<复核试算.json>"
python3 -B -m scripts.jambus_regression_history --worktree "<JamBus 工作树>" --output "<修后版本.json>"
python3 -B -m scripts.review_faults --output "<隔离故障.json>"
python3 -B -m scripts.review_pair --score "<答卷及裁定目录>" --worktree "<JamBus 工作树>" --output "<同版对照.json>"
```

- 复核试算先对 100 次历史调用逐一读取当时的派发、检查点和先前回执，再用结果选出 26 轮阻塞复核和 8 轮无修改实施。查看 `rounds` 中的 `before` 和 `after`，以及 `paul` 中的六轮专项。多次出现相同状态不证明证据相同。缺派发、强制复核、范围变化、拒收、失败和待验证项均保留。收尾统一按 30 秒计价，涉及的时长不能计为节省。
- 修后版本核对补充早期 `review_trial_cases` 样本结束后的 P36、R19 证据。版本追溯命令的退出码只反映能否取证，判断候选失败请看 `candidate.summary`。故障试算在临时目录使用隔离进程，对照替换前后退出、写入连续失败、旧档升级和跨功能依赖，分别记录漏报、误报与未执行。
- 同版审查使用 `abe6c0fc` 的 84 个文件。可用 `python3 -B -m scripts.review_pair --prepare "<新建私有目录>" --worktree "<JamBus 工作树>"` 重建五份输入。输入包含本地源码，只向每位独立审查者提供对应的一份。四份各含一个功能计划，一份含全部计划。按触发条件和实际后果人工归并，保留部分覆盖和评级差异。评分读取 `answer-{P,C,D,R,all}.json` 及绑定答卷摘要的 `adjudication.json`，不重跑审查。一次对照不能估计线上召回率。

## 界面预览

### 从需求输入开始

通过任务队列切换多个需求，并沿左侧流程导航查看每个需求所处阶段。新需求可以粘贴链接、上传文档或直接粘贴正文，也可以接入已有需求文档、Plan 和 Worktree。

![需求接入与流程导航](docs/images/requirement-intake.png)

### 人工验收与测试门禁

执行完成后，控制台会给出最小人工验证路径、详细测试用例和关键日志筛选词；P0 / 必测项全部通过后才能进入 Commit。

![人工验收、测试案例与日志门禁](docs/images/manual-acceptance.png)

### 文字和截图一起反馈

人工验收返修与 Commit 后 Bug 修复都支持文字、截图或两者组合提交；图片可以选择、粘贴或拖入，只保存在本地任务运行目录，不会进入 Worktree 或 Commit。

![Bug 描述与问题截图输入](docs/images/feedback-with-screenshots.png)

## 主要能力

- 输入网页链接、上传文档或直接粘贴需求内容。
- 链接需求可使用通用正文导入或官方 Lark CLI，先保存原文和章节覆盖再进入讨论；读取方式和附件策略可按项目及任务设置，读取失败可单独重试。
- **未发布：多文档读取。** 同一需求最多可添加 10 个文档链接，每行一个，也支持空格和逗号、分号分隔。Lark CLI 逐份读取并保留来源及失败原因，全部正文完整后才能讨论；失败时保留已读材料，旧任务中拼接的多个链接可直接重试。多文档手工导入需确认全部来源的正文覆盖。
- 新需求的 Worktree 基准从 Profile 主仓库读取，以分组下拉框展示本地分支和已有远端跟踪分支；进入 Worktree 阶段后，创建前仍可重新选择基准，切换成功后自动保存并更新预检，不自动 Fetch。
- 明确的小改动可选“轻量直改”：先沿用现有只读讨论核实依赖与待确认项，确认后本地生成最小执行单，省去完整 Plan Agent 和逻辑 HTML。
- **未发布：直接执行模式。** 新建需求时选择“直接执行”，先完成只读 discussion / ask-first；有未回答问题或实施前阻塞时等待，回答并重新核实后自动生成本地轻量执行单、准备 Worktree，开始标准实施、自检与独立 Review。支持链接、上传文档和粘贴内容，省去完整 Plan 与逻辑 HTML；仍保留所选验收流程和单独的提交授权。可取消尚未开始的自动执行；需求原文、代码基准或验收设置变化时停止续接并提示核对。旧任务不会自动开启。更新服务后刷新页面可见该选项，服务重启应等待后台任务空闲。
- 模糊、跨模块或高风险需求保留只读 discussion / ask-first，再生成完整执行 Plan。
- **未发布：讨论报告定向修复。** 新运行的讨论若返回损坏 JSON 或结构错误，会保留原文、有效 Schema 和字段诊断，在同一份需求、代码及回答下最多修复一次（180 秒）；修复轮不重新调查代码，结果仍须通过完整校验，不能删除问题或改变规则。新报告中的单个目录尾斜杠会按固定代码基线规范化，文件尾斜杠、越界与 Git 元数据路径仍拒绝；已有检查基线不迁移。修复失败、原文超限或重复字段值冲突时保留具体错误，阻止再次全量重试。更新需在后台任务空闲时重启服务；不会自动重放更新前缺少输入绑定的旧报告。
- 讨论尚有高返工问题时不能生成 Plan；方案分析中新发现的实施阻塞必须关闭后才能批准、创建 Worktree 或执行，退回讨论后需重新确认结论。
- **未发布：技术核实记录与入口。** 技术核实单独记录已确认事实、实施前阻塞与实现后待验证项；可点击“核实阻塞”继续只读调查。常规编译、真机与后台验收按项目政策保留在验收阶段，不能用重复生成相同 Plan 代替技术核实。
- **未发布：阻塞恢复。** 讨论页“核实阻塞”会提交已填写的回答和补充说明。未启用自动恢复的任务执行受阻时，在“本次变化/处理说明”中填写已修复内容或新规则，点击“重新核实并继续”：先在新会话只读检查当前代码与逐项阻塞，再继续批准范围内的剩余工作；仍缺必要条件时展示具体缺口及下一步。最新用户补充会保存供后续使用，用户反馈不等于自动测试通过，原有交付、Review 和人工验收门禁继续生效。更新后需在后台任务空闲时重启项目服务并刷新页面，旧服务上的新入口保持禁用。
- **未发布：按下一步恢复流程。** 已核实正常排除的反馈关闭误报；已有实现、只剩复测的反馈直接续接 Review/人工验收，保留原问题和必测用例，人工批准仍为未通过。待外部输入、可继续修复、待复验和已解决分开显示。同一代码、Plan、附件和用户输入不会重复启动相同复核；外部资料更新可选择“重新读取外部证据”。新反馈“仍然复现”必须重新核实。检查结果按稳定 ID、作用域和本轮执行证据更新，被替代失败留在历史；跳过检查、修改名称或接受超时断点不能消除真实失败。历史 Plan 段落和代码示例不再作为当前门槛，当前未解决项仍阻止放行。
- **未发布：选择处理方式。** 实施受阻或 Review 发现问题时，可像讨论澄清一样选择“按建议修复并继续”“已修复，检查后恢复验收”“补充资料或说明后继续”；实施阻塞还可选择核对正常情况的适用范围。每项说明提交后的动作；补充资料和范围核对需要填写说明，修复选项无需重复编写执行指令。提交一次后沿用本任务原有执行模式，服务端核对当前问题再继续；过期选项会拒绝执行并保留草稿。选择本身不会关闭失败、跳过 Review 或批准人工验收，也不授权修复其他任务。
- **未发布：前置核实与持续执行。** 在现有讨论和 Plan 中集中确认范围、依赖、历史失败处理及实施/验收边界；轻量入口也先只读核实。明确开始执行后，标准和快速模式都会持续实施、检查、定向返修和独立 Review；每批最多处理 6 次阶段接续，剩余工作在约 30–300 秒后自动续接，不以累计修复次数要求再次确认。连续两轮未关闭检查缺口或审查问题时停止等待人工处理；临时只读服务故障最多自动重试 3 次。真实失败和未验收项保留，成功后自动进入验收或 Commit 页面。用户可随时暂停；真正不可取得的外部输入仍明确等待，不能伪造通过。旧任务不会因打开页面自行启用，新策略在下次明确执行或返修时生效；不自动 Commit、Push、Merge 或批准验收。
- **未发布：统一检查结果与服务自动续接。** 检查的原始失败、任务适用性和下一步分别保存，服务端统一供门禁和页面使用；已知维护检查支持固定结构请求，不再依赖命令展示文字。只读核实及 Review 遇到受信执行器确认的临时服务异常时，自动按约 30、90、180 秒间隔续接。持续执行与历史恢复轮次均最多自动续接 3 次，耗尽后提供“重试连接”。真实功能失败、用户暂停和人工验收门禁保留，新反馈或版本变化必须重新核对。完整流程回归命令及边界见 [检查结果与自动续接](docs/check-results-and-recovery.md)。
- **未发布：减少重复复核与任务 Token 预算。** 只剩外部缺口且材料未变时，普通继续和总监代选保持等待；有完整依赖声明的检查只复核变化项，完整问题账本与门禁保留。Review、阻塞复核和版本分析将昂贵推理档位限制为 high，实施沿用原配置；固定提示规则前置。任务页显示已报告的输入、缓存输入、输出及分阶段汇总，支持设置任务预算；达到预算后停止下一调用，未上报部分显示未知。详见 [检查结果与自动续接](docs/check-results-and-recovery.md)。
- 同时输出 Markdown Plan 和自包含的逻辑验收 HTML；HTML 自动绘制节点连线蓝图，展示需求主流程、判断条件与异常/回退分支，并与验收项对应。
- 创建 Worktree 前先展示真实 dry-run；也可以接入已有 Worktree。
- 任务顶部持续显示 Worktree 名称、状态、分支和路径，并支持复制路径；非当前流程阶段只允许回看。
- 项目级 Worktree 管理：从任务队列打开“清理 Worktree”，查看当前仓库的 linked Worktree；只允许清理位于 Profile `worktreesRoot`、Git 状态干净且未被未归档任务占用的目录。清理使用 `git worktree remove`，不使用 `--force`，不删除分支。
- 每个需求可绑定一个独立的 Codex App 人工聊天；默认沿用现有 Codex 环境，也可按需配置单个或多个连接，打开时沿用绑定方式。
- 快速修改复用后台执行 Thread，一轮完成实现和自检；人工聊天与后台执行隔离，避免多客户端争用同一个 writer。
- 在任务绑定的 Worktree 中执行 Codex 和项目 Skills。
- **未发布：Skill 来源绑定。** 按任务当前工程或 Worktree 解析阶段 Skill，显示具体文件或缺失、冲突、跨工程链接等来源问题；可用 Profile 的 `skillSources` 明确选择项目内或适用的共享来源。不会按同名技能静默切到其他项目。文件哈希只标识来源，不代表 Agent 已读取、执行或验证通过。
- **本地试点：工作流效果评估（E）。** 用冻结的同批任务对照普通／挑战 Review，匿名核对漏项和误报，记录真实耗时与可取得的用量。离线运行，不修改生产任务或默认审查策略；用法见 [工作流效果评估](docs/workflow-evaluation.md)。
- **未发布：需求与证据追溯。** 已确认规则关联检查和人工用例，分别展示预期、实际记录与缺口。必需检查核对源码内容、Plan、规则版本和实际执行轮次记录；这些依据未变时可复用旧轮次证据，不要求所有检查每轮重跑。原结果、失败历史及缺少来源信息的 legacy 记录继续保留；未运行、证据过期或 Review 通过均不会冒充功能验收通过。
- **未发布：阻塞恢复优化。** 检查明确区分修复、补证、独立审查和运行验收；过期的 passed 记录可接续补证，仍保留门禁。已批准且完整声明输入依赖的检查绑定保存的批准 Plan 正文，追加实施记录不再单独让该证据过期；源码、批准正文、规则、材料、反馈和附件变化仍按其依赖失效，旧证据不自动迁移。
- **未发布：检查口径替代。** 新检查可用精确的 `check_id + scope`、替代原因及 `executor` 提议替代旧检查，继续经过原批准流程；遗漏不等于删除，阶段、必需性和原规则覆盖必须保留。支持 A→B→C 的多代替代：每一代均须有完整批准记录，且当前末端检查取得有效通过证据，旧行才保留原状态转为历史提示。草案、断链、歧义、循环及缩小原规则覆盖不能放行；新证据失效后重新阻塞，不改写原账本或失败历史。
- **未发布：Review 逐项复核。** 新一轮审查须逐项说明旧发现已解决、仍需修复或尚未覆盖，并绑定本轮输入及具体证据引用。缺项、格式错误或缩小范围不能被总体 pass 覆盖；同一输入连续两次无有效覆盖进展即停止重复调用，原记录缺失则直接保留具体缺口。停止后手动继续也只补审，快速入口同样执行独立 Review；未核实的候选负面发现先走只读核实。新发现、摘要改写和历史字段整理不延长重试；原发现文件按实际内容观察，Git 忽略或隐藏其变化时仍可在稳定后自动续接补审。真实缺陷继续定向返修，临时断线仍按原退避策略重连。文件引用不能单独证明功能正确；设备和升级验收继续单独记录。
- **未发布：恢复边界补强。** 复合检查的单一步骤通过不能覆盖其余失败；人工验收、提交及 Review 复用前重新核对关闭记录对应的源码和输入，同一内容的暂存和提交不使新记录失效。取消后继续保留补审/验收返修范围、反馈、附件与人工勾选，暂停期间不自动运行。没有具体发现却要求返修的新报告按输出错误重试；已保存的此类报告须由完整任务范围的新独立审查提供明确核实记录。被拒报告中的未核实候选文件也参与稳定变化观察，但修改文件只触发核实，不直接关闭问题。
- **未发布：明确发起的验收返修。** 从人工验收页提交返修后，标准和快速模式均进入新的执行轮次并完成独立 Review；保留原反馈、附件、检查和人工勾选记录，返修完成后仍需人工复验。启动前核对 Worktree 占用和服务状态，排队被拒时保留原验收状态，重试仍是定向返修。历史等待验收、暂停或已结束任务不会因此自动重开。
- 将实施与 Code Review 分开，Review 不通过时进入定向修复。
- **未发布：维护日志检查按任务范围判断。** 本任务日志有效且可检索时，服务端会重跑扫描并核对无关错误文件与 HEAD。确认是其他任务的既有格式问题后，保留原 failed 和维护问题，但不阻止本任务继续 Review/人工验收；本任务新增错误、无法核实的失败和明确要求全库修复的任务仍会拦截。
- **未发布：日志输出记录与中断后恢复。** 已知维护日志命令末尾保存 stdout 到文件的记录也逐条核实；服务端只重建只读扫描，不执行原命令或写入该文件。重核请求失败后，若最近未消费的成功核实与当前代码、Plan、附件、问题和用户说明完全一致，可复用其证据，再运行当前交付及 Review 门禁。原失败与中断历史保留；新增失败反馈或依据变化时重新核实，同一问题不再同时显示已解决与待修复。
- **未发布：技能维护检查按批准范围判断。** 对明确另行治理的旧技能入口和已跟踪缓存告警，服务端对照当前与隔离 HEAD 的严格检查、脚本及受影响文件；证据一致才取消对业务任务的误阻塞，严格检查仍记录 failed。本任务引入的错误、未知告警或纳入范围的技能治理继续拦截；正常 Review 和人工验收仍需完成。旧业务校验器与新需求冲突时必须修正验证逻辑并实际重跑，不适用维护问题豁免。
- 执行是否完成同时检查明确的实施结果、阻塞清单、自动检查和真实任务改动；功能任务仅改 Plan、文档或日志会停留在执行页。纯文档任务在输入时选择“仅文档修改”；标准与快速模式使用相同交付门禁。
- 生成人工验收最短路径、详细测试案例和关键日志筛选词。
- 人工验收返修和 Commit 后 Bug 修复都可附加多张截图，支持选择、粘贴、拖入、预览和单张删除。
- Commit 前逐项选择本次要提交的文件，并重新校验真实 Git 状态；可先只 Stage 当前选择的文件，未选文件保留在 Worktree。
- Commit 后发现问题时，复用当前 Worktree 和任务记忆，在 Bug 修复模块内完成定向修改、Review、复验和新 Commit，不重新执行 Plan。
- Commit 与 Bug 修复闭环后，可只读提炼最多 5 条经验候选；候选按稳定事实、决策、手册、踩坑、验收规律、Skill 或自动化分类，并保留直接证据。Skill 和自动化类型仅表示建议，不会自动创建或执行。
- **未发布：经验入口与状态整理。** “提炼本次经验”产生本次任务的经验；“经验库”集中审核和管理；“本任务参考的经验”查看本任务收到、采用及落实了哪些历史经验。启用仓库经验后，项目专属条目保留到项目 `Doc/knowledge/`，跨项目条目仍保留到本地运行目录。保留、Git 共享和发布分别记录；单独发布成功后才显示“已发布可检索”，供后续任务按需检索。
- **未发布：经验范围与归档管理。** 经验按适用范围分为“当前项目”和“跨项目通用”；首页“经验库”分别展示跨项目通用经验和每个项目的专属经验。经验库可按状态及范围筛选，支持调整范围、保留、忽略、单独发布和取消共享。适用范围、审核结果与共享状态相互独立，已归档任务的经验仍可管理和导出。
- **未发布：知识包导入导出。** 已保留条目可选择导出为通用知识包，ZIP 内含可直接阅读或交给 AI 的 `knowledge.md`，以及可导入其他 DevConductor 的 `knowledge.json`；导出不依赖 Memory Hub。接收方导入 ZIP 或 JSON 后，条目进入所选项目的独立本地知识清单，全部重新待审且未共享。
- 已发布经验可以取消共享并停止后续召回，条目回到“已保留未发布”。仓库条目将撤回状态写回文件，需 Git 共享才传给其他设备；Memory Hub 条目将远端记忆转为 `deprecated`，保留原 Memory ID 与取消时间，之后可重新发布。
- 内置轻量 SQLite Memory Hub；DevConductor 工作流和可独立安装的 Codex Plugin 共用同一后端，按 Git `origin` 识别项目并支持手动覆盖，不使用本机路径作为共享身份。
- 每个任务提供独立 Ask 只读问答，可询问当前实现、状态来源、相关文件和修改影响范围，不改变任务阶段。
- 多需求队列可切换查看，支持归档、删除、恢复和有限并行。
- 可主动开启浏览器任务通知；任务开始、排队、进入新阶段、完成或需要处理时提醒。首次加载只建立状态基线，前台显示页面内提示，页面在后台时发送系统通知；点击通知可返回对应项目与任务。
- Project Hub 统一展示所有项目、全部任务和经验库；左侧项目轨道可随时切换，后台任务不会因切换视图而停止。
- 可以从控制台扫描本地 Git 项目生成 Profile，也可以接入已有 Project Profile；添加前必须先查看 dry-run 预览。
- 每个项目由独立 Profile 配置，不在服务代码中写死路径。

## 运行环境

必需：

- Python 3.10 或更高版本
- Git，并支持 `git worktree`
- 可正常运行的 Codex CLI
- 一个本地 Git 项目

可选：

- Node.js：用于 `app.js` 语法检查和部分前端逻辑测试。
- 官方 [Lark CLI](https://github.com/larksuite/cli)：自动读取飞书 / Lark Wiki 或文档时需要，并须具备当前用户授权。`lark-shared`、`lark-wiki`、`lark-doc` Skills 可提供操作指导，缺失只显示诊断提示。
- 可访问来源文档的浏览器或其他工具：用于获取待导入正文，按该来源的权限要求使用。通用导入无需 Chrome 或 Codex 桌面；控制台未实现后台自动 Chrome 读取。
- 项目 Skills：Profile 中引用的 Skill 必须已能被 Codex 发现。

服务端只使用 Python 标准库，不需要执行 `pip install`。

## 目录结构

```text
DevConductor/
├── hub.py                         # 多项目 Hub、Worker 路由与全局并发门禁
├── server.py
├── source_reading.py               # 正文快照校验、覆盖门禁与读取错误分类
├── lark_source.py                  # Lark 原文及内嵌表格解析
├── codex_connections.py            # 后台与桌面 Codex 连接配置
├── memory_hub.py                  # 可独立部署的共享记忆 HTTP 服务
├── memory_client.py               # 工作流侧 Memory Hub 客户端
├── app.js
├── index.html
├── start.command
├── profiles/
│   └── example.json                  # 不含个人路径的通用 Profile 模板
├── schemas/                          # Codex 结构化输出协议
├── docs/                             # 部署、连接与共享记忆说明
│   └── examples/plan-blueprint.html   # Plan 逻辑蓝图样式示例
├── scripts/
│   └── create_git_worktree.py        # 通用 Git Worktree provider
├── skills/
│   └── project-flow-setup/            # 为新项目生成 Profile 的 Skill
├── plugins/
│   └── devconductor-memory/       # 可独立安装的 Codex Memory Plugin
└── tests/
```

运行时状态保存在：

```text
.runtime/<project-id>/tasks/
.runtime/<project-id>/tasks/<task-id>/source/  # 正文版本快照与 Lark 原始读取结果
.runtime/<project-id>/knowledge-library.json  # 未发布：导入知识清单，与开发任务独立
.runtime/hub/projects.json         # 工具目录外 Profile 的本机路径引用
.runtime/hub/logs/                 # 各项目 Worker 日志
.runtime/hub/job-slots/            # 跨项目并发锁
.runtime/memory/memory.db          # 本机 Memory Hub 数据库
.runtime/memory/api-key            # 自动生成的本机 API Key
```

不同 Profile 的任务队列和任务记忆互相隔离，`.runtime/` 已加入 `.gitignore`。

## 5 分钟快速开始

如果要把工具安装到另一台电脑，或需要规划主仓库、文档和隔离执行目录，请先阅读 [本机部署与目录选择策略](docs/local-deployment.md)。现有项目无需移动；没有现成规范时才使用本机托管目录。

### 1. 获取代码

安装已发布的固定版本：

```bash
git clone --branch v2.7.0 --single-branch https://github.com/CandyAlla/project-flow-console.git dev-conductor
cd dev-conductor
```

按 Tag 安装时会处于 detached HEAD，代码固定在该版本。如需跟随 `main` 开发分支，将上面的 clone 命令替换为 `git clone --branch main https://github.com/CandyAlla/project-flow-console.git dev-conductor`。

兼容说明：产品品牌已更新为 DevConductor；GitHub 仓库地址、`$project-flow-setup` Skill 名称和 `PROJECT_FLOW_*` 环境变量暂时保留旧技术标识，现有安装目录和任务数据不需要迁移。

### 2. 安装配置 Skill

Skill 的唯一源文件位于本工具目录：

```text
skills/project-flow-setup
```

推荐使用软链接让 Codex 自动发现它：

```bash
mkdir -p ~/.codex/skills
ln -s "$PWD/skills/project-flow-setup" ~/.codex/skills/project-flow-setup
```

如果目标路径已存在，先检查它是否已经指向当前工具，不要直接覆盖。安装后新建一个 Codex 任务，即可调用 `$project-flow-setup`。

### 3. 为项目生成 Profile

在 Codex 中输入：

```text
使用 $project-flow-setup 配置 /absolute/path/to/your-project
```

Skill 会先只读扫描：

- Git 根目录、当前分支和未完成的 Git 操作
- `AGENTS.md`、工程手册与项目事实入口
- `Doc/Skills`、`Docs/Skills`、`.codex/skills` 等 Skill 目录
- 文档、Worktree、Plan 和 HTML 的建议路径
- 已有目录规范与 `~/ProjectFlowData/<project-id>` 托管 fallback
- 是否存在 `.gitmodules`

它会先执行 dry-run。确认路径、分支和 Skill 链正确后，再生成：

```text
profiles/<project-id>.json
```

也可以不通过 Codex，直接运行确定性脚本：

```bash
python3 skills/project-flow-setup/scripts/configure_project.py \
  /absolute/path/to/your-project \
  --dry-run

python3 skills/project-flow-setup/scripts/configure_project.py \
  /absolute/path/to/your-project
```

常用的自定义示例：

```bash
python3 skills/project-flow-setup/scripts/configure_project.py \
  /absolute/path/to/your-project \
  --name "My Project" \
  --id my-project \
  --base develop \
  --docs-root /absolute/path/to/MyProjectDocs \
  --worktrees-root /absolute/path/to/worktrees \
  --verification-source "Application Log" \
  --verification-source "Test Report" \
  --dry-run
```

使用 `--help` 查看全部参数：

```bash
python3 skills/project-flow-setup/scripts/configure_project.py --help
```

### 4. 启动多项目控制台

macOS 的 `start.command` 固定使用 `/usr/bin/python3`，不会自动采用 PATH 中另行安装的 Python。先检查该解释器是否满足 Python 3.10+：

```bash
/usr/bin/python3 --version
```

满足版本要求时，可以运行以下入口，默认同时启动本机 Memory Hub：

```bash
./start.command
```

未设置 `PROJECT_FLOW_PROFILE` 时，`start.command` 默认启动 Project Hub。Hub 自动发现 `profiles/*.json`，项目 Worker 在首次进入项目或汇总跨项目数据时按需启动。

即使当前还没有任何 Profile，Hub 也可以启动；页面会直接进入“所有项目”，通过“＋ 添加项目”完成第一次配置。

如果 4318 上已经有旧的单项目服务在运行，`start.command` 会直接打开它，不会为了切换 Hub 而中断正在执行的任务；等任务完成并正常停止旧服务后，再次启动即可进入 Hub。

也可以使用 PATH 中的 Python；系统解释器不满足要求时，使用此方式，并先确认 `python3 --version` 为 3.10 或更高版本：

```bash
python3 --version
python3 hub.py --port 4318
```

直接运行 `hub.py` 或 `server.py` 不会自动启动 Memory Hub。需要使用本机共享记忆时，在工具目录的另一个终端运行 `python3 memory_hub.py --port 4328`；已连接其他 Memory Hub 时沿用现有配置。启动与连接方式见 [Memory Hub 部署说明](docs/memory-hub.md)。

打开 `http://127.0.0.1:4318/` 后：

1. 左侧最窄的项目轨道用于切换项目；顶部“⌂”进入所有项目首页。
2. 所有项目首页可以查看全部任务和经验库。
3. 点击“＋ 添加项目”，在 macOS 上可点“选择文件夹”选取 Git 项目根目录，也可以手动输入目录或切换到“使用已有 Profile”并填写文件绝对路径。
4. 扫描只读预览通过后，点击“确认添加”才会生成或登记 Profile；不会创建 Worktree、执行 Plan 或修改项目代码。

每个项目继续使用独立的 Profile、Worker 进程、任务目录、Codex 会话和 Git 写锁。切换项目只改变当前视图，不会停止其他项目正在运行的任务。

同一个项目运行目录同一时间只允许一个控制器占用；如果已经有单项目服务或另一个 Hub Worker 在运行，新进程会拒绝启动该项目，避免两个进程同时写 `task.json`。

### 5. 单项目兼容启动

需要保持旧的单项目入口时，显式设置 Profile：

```bash
PROJECT_FLOW_PROFILE="$PWD/profiles/my-project.json" python3 server.py
```

也可以临时覆盖端口：

```bash
PROJECT_FLOW_PROFILE="$PWD/profiles/my-project.json" \
python3 server.py --port 4320
```

macOS 在 `/usr/bin/python3` 满足上述版本要求时，也可以使用：

```bash
PROJECT_FLOW_PROFILE="$PWD/profiles/my-project.json" ./start.command
```

服务只监听 `127.0.0.1`。启动日志会打印实际地址，例如：

```text
My Project · DevConductor: http://127.0.0.1:4318/
```

在浏览器打开该地址即可。

单项目模式与已有任务数据保持兼容，但不会显示项目轨道和所有项目首页。

### 6. 更新已有安装

先保存页面中尚未提交的表单草稿，等待后台任务结束，再正常停止 Hub 或单项目服务。`main` 安装可在处理完本地改动后执行 `git pull --ff-only`；按 Tag 安装的版本不会自动跟随 `main`，应切换到选定的新版本 Tag。

更新代码后重新启动服务，再刷新浏览器页面。重复运行 `start.command` 会打开已有服务，不会为该进程加载新代码。任务数据、Profile 和共享记忆的备份方法见 [更新与备份](docs/local-deployment.md#十更新与备份)。

## 多项目架构与并发

DevConductor 使用 `Project Hub + 每项目独立 Worker`：

```text
Browser
  └── Project Hub :4318
        ├── Project A Worker → Profile A → Repo / Worktrees / .runtime/A
        ├── Project B Worker → Profile B → Repo / Worktrees / .runtime/B
        └── Project C Worker → Profile C → Repo / Worktrees / .runtime/C
```

Hub 只负责项目注册、API 路由、聚合视图和全局并发门禁。实际需求流程仍由原有单项目 `server.py` 执行，因此不会在一个进程里动态替换 `REPO_ROOT`、`TASK_ROOT` 或 Git 上下文。

默认并发限制：

- 单项目最多 8 个后台任务。
- 所有项目合计最多 16 个后台任务。
- 同一个项目的 Git 写操作继续使用该 Worker 内的独占锁。

可以在启动 Hub 前调整：

```bash
PROJECT_FLOW_PROJECT_CONCURRENCY=8 \
PROJECT_FLOW_GLOBAL_CONCURRENCY=16 \
python3 hub.py
```

项目 Worker 不是常驻 Agent。没有阶段正在执行时，它只保存和提供任务状态；每条需求的上下文仍由 `task-memory.json`、Plan 路径与 Hash、Codex session / Thread 和 Git 指纹恢复。

## 如何使用控制台

### 动物办公室

工作台标题下方常驻五个工位。点击伙伴查看它的任务，按 Esc 或点击右上角的收起按钮回到横排工位。「我的版本任务」保留右下角可拖动的小猫。两处都能从顶部「动物办公室」打开浮窗。拖动浮窗标题栏可以移动，左下角能调宽度，右上角可以在新标签页打开 [独立办公室](http://127.0.0.1:4318/office)。

首页汇总所有项目。切换项目时，窗外风景和任务列表跟着切换，五只伙伴、等级、金币和装扮在同一浏览器和服务地址下共享。点击工位查看伙伴的任务，点击任务进入对应工作台。版本任务页里的办公室显示整个项目，独立页可以只切换办公室，不影响工作台当前选择。

- 糯米负责需求分析，豆包负责开发，栗子负责审查，团子负责测试，阿策负责总监协调。排队、运行、等待外部输入、阻塞和待人工处理会分别显示。办公室跟随任务列表刷新，只在连续两次观察到同一任务交接时播放交接动画。数据过期会提示未同步。
- 「开个会」提供「快速播报」和「标准例会」。快速播报、摸摸、投喂和装扮在浏览器内完成，不调用模型。团队成长按浏览器读到的任务完成、审查通过、验收通过记录分别去重，归档本身不会计为完成。已上报的 Token 和模型活跃时间仅用于展示工作量。
- 浏览器本地存储只记录任务的项目和任务标识、已获奖励、养成和界面偏好。清理站点数据会清除这些记录，下次读取任务时可从仍有依据的成果重新计算任务奖励。

#### 标准例会

1. 在当前项目的办公室选择「开个会 → 标准例会」，或打开[会议列表](http://127.0.0.1:4318/office/meeting)。列表优先选中「我的版本任务」标记的当前版本。没有指定当前版本时手动选择。在所有项目首页需要先选一个项目。
2. 核对议题和会前资料。开始时固定该项目、版本的本地需求清单、执行进度、总监队列、已发布决定及仍与本版匹配的分析线索。关联的任务随需求归属计一次，未关联的需求也纳入讨论，未分版的记录不计入。快照不会自动重读 PRD 或运行测试。
3. 点「开始标准例会」会通过全局后台 Codex 连接发送筛选后的版本摘要、议题和发言。通常需要 7 次模型调用。糯米、豆包、栗子、团子独立分析，栗子向豆包追问，豆包回应，阿策对照上次安排生成纪要。可以在汇总前插话，追问会增加模型调用。例会按项目互斥，Hub 与后台任务共用全局执行名额。
4. 可关闭页面，稍后从会议列表继续查看。点击发言和纪要中的编号可回看当时的依据，打开最新需求或任务时以工作台实际状态为准。会后追问、选择方案或撤回选择均使用原快照生成新版，保留原纪要。要纳入新进度，请重新开会。所有意见仅供决策，不会审批、派单、改任务或改代码。
5. 快照和纪要保存在本机 `.runtime/<项目标识>/office-meetings/`，包含内部项目资料。可打印或保存含依据及完整发言的独立 HTML。停止、模型失败或服务中断会保留已有发言，不会用预设台词补齐纪要。

### 任务流程

| 阶段 | 发生什么 | 写入边界 |
|---|---|---|
| 需求输入 | 输入链接、文件、正文，或接入已有文档和 Worktree | 上传文件仅进入本地任务目录 |
| 文档读取（讨论前置） | 选择导入或 Lark CLI 的链接先准备原文，核对正文覆盖和附件策略；保存后单独开始讨论 | 正文、覆盖记录和原始接口结果仅保存到本地任务目录 |
| 讨论澄清 | 标准与轻量需求均先读取项目事实，集中核对依赖与必要决定 | 严格只读 |
| Plan 验收 | 标准需求生成 Markdown Plan 和逻辑 HTML；轻量直改本地生成最小执行单 | 服务落地草案，不实施代码 |
| Worktree | 选择基准分支、查看预检，再创建或绑定已有 Worktree | 切换基准只保存选择与预检；创建或绑定需单独点击 |
| 执行 | 在 Worktree 内执行 Plan 和项目 Skill 链 | 不自动 Commit、Push、Merge |
| 人工验收 | 展示最小验证步骤、详细用例和验收日志；问题反馈可填写文字或附截图 | 用户逐项确认 P0 / 必测项；截图仅进入任务运行目录 |
| Commit | 刷新 Git 摘要、逐项选择文件并校验状态指纹；可单独 Stage | Stage 只暂存选中文件；Commit 需要单独确认，只提交选中项，未选文件保留 |
| Bug 修复 | 根据文字、截图或两者组合，在本模块内完成定向修改、Review、人工复验和新 Commit | 不重新执行 Plan；复用当前 Worktree，不重写旧 Commit |
| 提炼本次经验 | 从任务记忆引用、Plan Hash、Commit、变更文件和验证证据中生成 0–5 条经验候选，并逐条审核 | 严格只读；候选与审核状态仅保存到 `.runtime`，不自动发布 |
| Ask | 基于当前任务、Plan、持久记忆和 Worktree 回答实现问题 | 严格只读，不修改文件，不改变流程阶段 |

任务在后台运行时可以切换查看其他需求。服务重启后，进行中的操作会标记为中断，已有文档和 Worktree 改动会保留，可从对应阶段重试。

左侧导航区分“当前”阶段与只读回看。回看非当前阶段时，输入和执行入口会锁定，可点击“返回当前阶段”继续处理；返修使流程退回执行时，页面会跟随实际阶段。任务顶部的 Worktree 信息栏可用于确认本次执行目录和分支，路径生成后即可复制。

**未发布：归档任务的沉淀管理。** 沉淀条目的审核、范围调整、共享管理与导出独立于任务阶段和归档状态，不需要恢复任务。

任务队列顶部的“开启任务通知”会请求浏览器系统通知权限。通知默认关闭；只有用户授权后才启用。控制台页面需要保持打开，系统通知才会持续工作；页面处于前台时只显示 Toast，后台时才弹系统通知，多标签页会通过本地租约避免重复提醒。

## 轻量直改与标准需求

新建任务时先选择需求处理方式：

| 需求处理方式 | Codex 前置轮次 | 产物 | 适合场景 |
|---|---:|---|---|
| 标准需求（默认） | discussion + Plan | 完整 Plan Markdown 与逻辑验收 HTML | 链接/文档输入、方案有分支、跨模块或高风险需求 |
| 轻量直改 | discussion | 确认后本地生成最小 Markdown 执行单 | 参数、文案、局部 UI 和边界明确的小改动 |

轻量直改只接受最多 12000 字符的粘贴内容。创建后先只读核实代码、依赖及可能影响方案的决定；用户在现有讨论页确认后生成轻量执行单，再准备 Worktree。快速执行复用后台 Thread 完成实施与自检，随后执行独立 Review。

## Codex App 联动与两种执行模式

任务创建后，页面顶部会出现“Codex App 人工聊天”面板。点击“新建聊天并在 Codex App 打开”后，控制台会通过官方 [Codex App Server](https://learn.chatgpt.com/docs/app-server.md) 协议创建独立人工聊天，并记录到当前任务：

```text
task.sessions.codexApp
task.codexApp.threadId
task.codexApp.deepLink
task.codexApp.cwd
```

人工聊天与快速模式使用的后台执行 Thread 相互隔离。创建人工聊天时会启动一次短生命周期 App Server，写入名称和项目目录后等待进程完全退出、释放 thread writer，再跳转到 Codex App；已经绑定的人工聊天再次打开时不会由控制服务 `thread/resume`，因此不会和桌面 App 争用 writer。

后台快速执行每轮使用独立的 App Server 进程。每轮结束（包括失败、停止和超时）后，控制服务会关闭该进程并等待 writer 释放，避免后台进程长期阻止 Codex App 归档。持久会话 ID 和历史仍保留，下一轮按需 `thread/resume`；其他并行任务不受影响。

Worktree 已准备完成且目录有效时，人工聊天连接该 Worktree；否则连接 Project Profile 的 `repoRoot`。如果绑定后项目目录发生变化，控制台会在新目录创建新的人工聊天并保留旧聊天。后台快速执行仍使用 `task.sessions.app` / `task.app`，不会被人工聊天的“新建”或“断开”操作清空。

已连接后还可以选择：

- **新建聊天**：在同一项目目录创建并绑定新的独立人工聊天，确认 writer 已释放后打开 Codex App；旧聊天保留在 App 中。
- **断开连接**：只解除当前需求与人工聊天的绑定；不会归档或删除旧聊天，也不会清除后台快速执行上下文。

任务正在执行时，人工聊天的打开、新建和断开会被禁用，避免同时切换目录或会话。断开后再次打开会创建新的独立人工聊天；快速模式仍按需创建或恢复后台执行 Thread。

| 模式 | 执行方式 | 独立 Review | 适合场景 |
|---|---|---|---|
| 快速修改（默认） | 持久 `codex app-server` Thread 完成实施和自检 | 实施完成后自动执行独立 Review | 小改动、验收返修、定向 Bug 修复 |
| 标准流程 | 原有 `codex exec` 实施会话，再运行独立只读 Review | 保留 | 大改动、共享逻辑、高风险需求 |

两种模式都会保留：

- 当前 Worktree 的写入边界。
- 最小人工验证步骤、详细测试案例和关键日志。
- P0 / 必测人工验收门禁。
- Commit 前真实 Git 状态与指纹复核。
- 不自动 Push 或 Merge。
- 标准流程的 Code Review 采用“无新进展超时 + 绝对上限”；有命令、消息或检查事件时自动续期。

新启动的快速任务同样必须通过独立 Review；历史 `skipped` 报告按原状态保留，不自动升级为通过。用户停止快速任务时，服务中断当前 Turn 并关闭该轮 App Server，其他任务继续运行。

已有 `.runtime`、任务、Worktree 以及 discussion / execution / review / ask session 会在加载时兼容迁移；不使用快速模式时，原有标准流程行为保持不变。

快速 Turn 默认采用两级超时：连续 600 秒没有新的命令、消息或文件进度时自动停止；持续有进度时自动续期，但单轮绝对不超过 1800 秒。无进度超时可配置为 120–1800 秒，绝对上限可配置为 600–3600 秒；页面仍可随时手动停止：

```bash
PROJECT_FLOW_QUICK_TIMEOUT=600 \
PROJECT_FLOW_QUICK_HARD_TIMEOUT=1800 \
PROJECT_FLOW_PROFILE="$PWD/profiles/my-project.json" \
python3 server.py
```

标准流程的 Code Review 默认连续 600 秒没有新事件才停止，绝对上限为 1800 秒；可单独配置：

```bash
PROJECT_FLOW_REVIEW_TIMEOUT=600 \
PROJECT_FLOW_REVIEW_HARD_TIMEOUT=1800 \
PROJECT_FLOW_PROFILE="$PWD/profiles/my-project.json" \
python3 server.py
```

Review 超时只会中断 Review，不会回滚实施结果或 Worktree 改动。页面会保留“继续上次 Code Review”入口：如果 Git 状态没有变化，则续接上次 Review；如果状态发生变化，则自动放弃旧 Review 会话并重新读取当前范围。

人工验收返修若停在“执行已部分完成”，且已有人工验收清单，可以选择：

- 继续现有修改并完成自检：从当前 Git Diff 和断点补齐剩余工作。
- 接受当前断点，返回人工验收：等待执行停止后，点击此按钮并确认。本轮自动自检仍视为未完整结束，Review 标记为 `skipped`；原验收勾选会保留，但验收通过状态会重置，仍需完成门禁并再次确认。

普通执行断点或缺少验收清单时不提供“接受当前断点”入口。提交人工验收前，页面会先读取最新任务状态；如果任务已回到执行中，则刷新到当前阶段，等待执行结束后再验收。

Ask 只读问答默认连续 120 秒没有新进度才停止；持续有命令、消息或检查事件时自动续期，默认绝对上限为 600 秒。无进度超时可配置为 60–600 秒，绝对上限可配置为 300–1800 秒，且不低于无进度超时。Ask 禁用子代理，并要求最多执行 8 次有明确路径范围的只读检查，优先使用当前任务记忆和最近变更文件。失败或超时后会解除旧 Ask 会话绑定，下一次提问从干净会话开始：

```bash
PROJECT_FLOW_ASK_TIMEOUT=120 \
PROJECT_FLOW_ASK_HARD_TIMEOUT=600 \
PROJECT_FLOW_PROFILE="$PWD/profiles/my-project.json" \
python3 server.py
```

沉淀提炼也采用两级超时：默认连续 600 秒没有新进度才停止；有命令、消息或检查事件时自动续期，单轮绝对上限为 1800 秒。可单独配置无进度超时（120–1800 秒）和绝对上限（600–3600 秒）：

```bash
PROJECT_FLOW_KNOWLEDGE_TIMEOUT=600 \
PROJECT_FLOW_KNOWLEDGE_HARD_TIMEOUT=1800 \
PROJECT_FLOW_PROFILE="$PWD/profiles/my-project.json" \
python3 server.py
```

沉淀阶段仍然只读，不会修改项目文件或 Git；超时后已有结果和 Worktree 改动会保留。

## 接入已有文档和 Worktree

控制台支持两种已有资产入口：

### 已有需求文档

- 填写需求文档绝对路径。
- 填写已有 linked Worktree 的绝对路径。
- 校验通过后，从只读讨论阶段继续。

### 已有执行 Plan

- Plan 必须是 UTF-8 Markdown。
- Plan 必须位于所填 Worktree，或 Profile 配置的 `docsRoot` 内。
- Worktree 必须属于 Profile 中的同一个主仓库。
- 校验通过后直接进入执行授权阶段，不重新生成 Plan。

服务会拒绝：

- 把主仓库本身当作 Worktree。
- 其他 Git 仓库的 Worktree。
- detached HEAD。
- 分支已经变化的已绑定 Worktree。
- 存在未完成 Merge、Rebase、Cherry-pick 或 Revert 的仓库。

## Project Profile

Profile 是控制台与项目之间唯一的配置协议。核心示例：

```json
{
  "schemaVersion": 1,
  "id": "my-project",
  "name": "My Project",
  "workspaceRoot": "/absolute/path/to/workspace",
  "repoRoot": "/absolute/path/to/workspace/my-project",
  "repositoryUrl": "https://github.com/team/my-project.git",
  "docsRoot": "/absolute/path/to/workspace/MyProjectDocs",
  "worktreesRoot": "/absolute/path/to/workspace/worktrees",
  "htmlTaskRoot": "/absolute/path/to/workspace/MyProjectDocs/Tasks/进行中",
  "defaultBaseBranch": "develop",
  "worktreeNamePrefix": "MyProject",
  "planRelativeDir": "Docs/plans/active",
  "projectFacts": [
    "AGENTS.md",
    "Docs/index.md",
    "Docs/Skills/README.md"
  ],
  "planTemplate": "Docs/rules/plan-template.md",
  "sourceReading": {
    "defaultReader": "auto",
    "attachmentPolicy": "optional"
  },
  "skills": {
    "discussion": ["discussion-only", "ask-first"],
    "plan": ["clear-html"],
    "execution": ["workmission", "change-guard"],
    "acceptanceFix": ["change-guard"],
    "review": ["code-review"]
  },
  "verification": {
    "sources": ["Application Log", "Test Report"],
    "policy": "AI 运行可自动化测试；设备验证由用户完成。"
  },
  "capabilities": {
    "initializeSubmodules": false
  },
  "memory": {
    "enabled": true,
    "endpoint": "http://127.0.0.1:4328",
    "teamId": "my-team",
    "apiKeyEnv": "DEVCONDUCTOR_MEMORY_API_KEY",
    "maxItems": 8,
    "maxChars": 6000,
    "timeoutMs": 1500
  },
  "port": 4318
}
```

关键规则：

- 所有根目录必须使用绝对路径。
- `repoRoot` 必须是准确的 Git 根目录。
- `repositoryUrl` 默认从 Git `origin` 自动读取，也可手动覆盖；SSH、HTTPS 和 scp 风格地址会规范化为同一个项目 key，本机绝对路径不会参与共享身份。
- `worktreesRoot` 不能等于或位于 `repoRoot` 内部。
- `htmlTaskRoot` 必须位于 `docsRoot` 内。
- `planRelativeDir`、`projectFacts` 和 `planTemplate` 必须是仓库内相对路径，不能包含 `..`。
- Skill 名必须是小写 kebab-case，并解析到可用的具体 `SKILL.md`。可选 `skillSources` 为名称绑定 `{scope, path}`：`project` 使用随当前 Worktree 解析的仓库相对路径，`shared` 使用经确认适用于本项目的绝对路径；两种路径都直接指向 `SKILL.md`，不能含 `..`。不配置时仍支持现有阶段名称数组，并显示实际解析结果或来源错误。
- `sourceReading` 可省略，默认自动选择链接读取方式、附件可选。设置只作为新任务默认值，具体规则见[链接文档读取](#链接文档读取)。
- Profile 是声明式数据，不能包含任意 shell、Hook 或 Git provider 命令。

完整字段说明见 [Project Profile Schema](skills/project-flow-setup/references/profile-schema.md)。

## 多任务与并行

默认最多同时运行 8 个后台任务，其余任务进入队列。可以在启动前调整为 1–8：

```bash
PROJECT_FLOW_CONCURRENCY=8 \
PROJECT_FLOW_PROFILE="$PWD/profiles/my-project.json" \
python3 server.py
```

每条需求拥有独立的：

- 状态记录
- Codex discussion / execution / review / ask 会话槽
- 后台快速执行 Thread 槽与独立 Codex App 人工聊天槽
- 持久任务记忆
- Plan、HTML 和 Worktree 绑定信息

它不是“每个需求常驻一个一直运行的 Agent”。后台 Worker 只在阶段执行时占用资源，任务上下文通过结构化状态、Codex session id、Plan 和 Git 指纹恢复。

为避免每轮反复发送完整上下文，DevConductor 使用增量 Prompt：稳定执行规则保存在工具 Skill 的版本化契约中；持久任务事实写入任务目录下的 `task-memory.json`，Prompt 只传绝对路径和 SHA-256；每轮只补充新增要求、Review findings、受影响文件和需要重新确认的验收项。旧任务会在服务启动时自动生成记忆引用，不需要迁移。

## 经验库与知识包

**未发布。** 本节描述当前工作区的经验入口、状态、归档管理及知识包能力；`v2.7.0` 尚不包含这些扩展。

经验管理分成三个入口：

| 入口 | 回答的问题 |
|---|---|
| 提炼本次经验 | 本次交付有哪些值得留给后续任务的经验？ |
| 经验库 | 哪些经验待审、已保留、已通过 Git 共享，哪些已经发布可检索？ |
| 本任务参考的经验 | 当前任务实际收到哪些经验，如何采用，有什么落实证据？ |

流程是“提炼 → 待审核 → 保留 → 单独发布 → 后续任务按需检索”。启用仓库经验的项目将项目专属条目保留到 `Doc/knowledge/entries/`，每条一个 Markdown 文件；跨项目通用条目仍保留在控制台本地。保留后尚未启用自动检索，点击发布并成功后才是“已发布可检索”。Git 提交/共享独立显示，不因保留或发布而自动提交、推送。不保留的条目显示“已忽略”，可重新保留。撤回后回到“已保留未发布”，保留正文与历史使用记录。已发布也不代表每次都能匹配、被采用或已落实；具体情况在“本任务参考的经验”中查看。

仓库文件是项目经验正文来源。文件名使用可读主题，稳定编号保存在文件内部；手工改名与旧编号文件名均可识别，单纯改名不改变发布状态。拉取包含合法 `Doc/knowledge/manifest.json` 的 checkout 后自动识别；只召回当前任务 Worktree 中有效发布的版本，旧分支缺失时不回退其他分支。正文或适用条件改变后需重新发布。Git 共享状态根据现有远端跟踪引用判断，并明确标注仅为本机观测。历史已保留条目通过显式迁移写入指定同仓 Worktree，不自动迁移待审、忽略或跨项目经验，不自动发布。配置与数据格式见 [项目经验随 Git 管理](docs/memory-hub.md#项目经验随-git-管理)。

适用范围与上述状态独立：

| 使用范围 | 适合内容 | 发布后的召回范围 |
|---|---|---|
| 当前项目（`project`） | 项目事实、架构决策、配置约定和验收规则 | 启用仓库经验时读取任务当前 Worktree 的已发布版本；未启用时沿用 Memory Hub 项目范围 |
| 跨项目通用（`cross-project`） | 已有证据支持、明确适用环境的通用方法或经验 | 同一 Team 的所有项目 |

两个范围都先生成待审候选。可以调整候选范围，再保留或忽略；保留不自动发布。已入仓库条目固定为项目专属，需要跨项目使用时导出后重新审核。Memory Hub 条目已经共享时应先取消共享，再调整范围。旧的 `global-candidate` 候选兼容为“跨项目通用”，不因名称转换而自动保留或发布。

项目“经验库”支持按范围筛选，并提供“全部 / 待审核 / 已保留未发布 / 已发布可检索 / 已忽略”状态筛选。首页经验库用分类页签区分跨项目通用知识与各项目专属知识，支持跨页签选择已保留条目并合并导出。展开卡片的“更多：类型、建议与导出”可选择导出条目，再在“导入 / 导出经验”中操作知识包。包内 `knowledge.md` 用于直接阅读或交给 AI，`knowledge.json` 用于导入其他 DevConductor；两者保留知识正文、来源、证据、适用与不适用范围，不携带发布 ID、连接凭证或本机绝对路径。即使项目没有 Git origin 或未启用 Memory Hub，仍可导出和导入。

Skill、自动化类型与“建议去向”用于后续判断。项目经验保留只写专门的经验文件，不自动改写功能 Wiki、创建或执行 Skill、创建自动化任务。

接收方选择目标项目并导入 ZIP 或 JSON。导入条目保存在该项目的独立本地知识清单，不创建开发任务；所有条目重新标记为待审、未共享。当前项目条目绑定接收方选择的项目，并保留原始来源。完全重复的条目跳过，内容有变化时保留为新的待审版本。先核对依赖、版本与适用环境，再决定保留及发布；原项目证据不代表接收方项目已经验收。

完整使用方式见 [经验库、知识包与共享 Memory Hub](docs/memory-hub.md)。

## 共享 Memory Hub

`start.command` 默认在 `127.0.0.1:4328` 启动本机 Memory Hub。各工作流阶段会限量召回当前 Task、Project、Team 与已批准全局记忆；后端不可用时自动退化到当前代码、Plan、Git 和本地 `task-memory.json`，不会卡住任务。

发布到 Memory Hub 的经验可在任务经验卡片或“经验库”点击“取消共享”。DevConductor 会先要求 Memory Hub 将远端状态改为 `deprecated`，确认成功后条目回到“已保留未发布”；取消后不会再参与正常召回，并可使用同一条目重新发布。仓库经验由仓库文件记录发布状态，不写入 Memory Hub。

真实记忆、SQLite 数据库、API Key、任务状态、聊天和日志都不提交到本仓库。GitHub 中只包含 Memory Hub 功能代码、Profile Schema、Codex Plugin 与部署说明。团队共享部署、权限边界、备份和 Plugin 配置见 [共享 Memory Hub 与 Codex Plugin](docs/memory-hub.md)。

## 链接文档读取

链接需求支持以下读取方式：

- **正文导入（`manual_import`）**：从有权限的浏览器、文档工具或其他渠道读取精确链接，再导入标题、完整正文和覆盖情况；无需 Chrome、特定插件或 Codex 桌面。控制台提供可复制的只读读取提示，不会自动操作 Chrome。
- **官方 Lark CLI（`lark_cli`）**：支持 `feishu.cn`、`larksuite.com` 和 `larkoffice.com` 的 `/docx/`、`/wiki/` 文档链接。服务使用现有飞书用户授权，执行固定的 `docs +fetch`，并尝试用 `sheets +csv-get` 读取可解析的内嵌表格。服务端对 CLI 返回的原文、章节和表格完整性元数据做确定性校验并保存，不依赖后台 Codex 二次复核。
- **Codex 直接只读（`codex_read_only`）**：适用于普通公开链接，在讨论中直接读取。飞书 / Lark 链接或要求附件必读时，须先通过导入或 Lark CLI 准备材料。

### 项目默认值与任务选择

Profile 可选配置 `sourceReading`；省略时为 `defaultReader: "auto"`、`attachmentPolicy: "optional"`。新任务可覆盖读取方式和附件策略，创建后将具体选择保存在任务的 `source` 中。

| `defaultReader` | 飞书 / Lark 链接 | 其他链接 |
| --- | --- | --- |
| `auto` | 正文导入 | 附件可选时 Codex 直接只读；附件必读时正文导入 |
| `auto_lark_cli` | 全部为受支持的飞书文档或知识库链接时选用官方 Lark CLI，其他飞书链接或混合来源使用正文导入 | 附件可选时 Codex 直接只读，附件必读时正文导入 |
| `manual_import` | 正文导入 | 正文导入 |
| `lark_cli` | 官方 Lark CLI | 回退为正文导入 |
| `codex_read_only` | 回退为正文导入 | 附件可选时 Codex 直接只读；附件必读时回退为正文导入 |

以上回退仅用于解析项目默认值。用户显式选择不适用于该链接或附件策略的读取方式时，后端会报错。`sourceReading` 只接受枚举配置，不支持任意 shell、provider 命令、可执行文件或凭据路径。

附件策略独立于读取方式：

- **可选（`optional`，默认）**：未读附件和引用保留提示；正文非空、覆盖完整且没有缺失正文章节时可进入讨论，不把未读内容视为已知事实。
- **必读（`required`）**：必须补齐全部未读附件和引用；`missingAttachments` 非空会阻断讨论和规划。正文完整性要求仍然适用。

Profile 默认值变更只影响新任务。旧任务没有保存附件策略时沿用 `optional`；旧 `chrome_mcp` 任务继续使用正文导入流程。

### 准备和使用材料

选择正文导入时：

1. 从有权限的渠道读取精确链接，对照目录补齐虚拟化或懒加载章节，保留正文中的表格、列表和代码块。
2. 填写文档标题、完整正文、已读章节、缺失正文章节和未读附件；附件必读时也须取得全部附件及引用内容。
3. 保存正文与覆盖情况。未保存草稿只在当前页面内存中，刷新或关闭页面会丢失；也可以先保存部分材料，稍后补齐。
4. 材料满足当前策略后，点击“使用材料”开始或恢复讨论。导入内容及覆盖情况由用户核对，不代表系统重新访问并核验了来源文档。

选择 Lark CLI 时，创建任务后自动读取并由服务端校验原文、章节和表格完整性元数据，材料就绪后同样需要点击“使用材料”才会开始讨论。无法读取的图片、画板、Base、表格或引用保留在未读列表；是否阻断由当前附件策略决定。读取阶段只使用飞书用户授权；页面显示的后台连接用于后续讨论，桌面聊天选择不会改变它。详见 [连接配置与读取环境](docs/codex-connections.md)。

讨论阶段且任务空闲时，可显式切换正文导入 / Lark CLI，并调整附件策略。切换读取方式会保留原讨论及正文历史，但需要重新读取或保存后才能继续；调整附件策略会重新判断已保存材料是否就绪。已有独立材料步骤的任务不能切回 Codex 直接只读来跳过材料门禁。新正文必须先用于讨论，才能生成 Plan。

正文及合并后的材料最多 2000000 个字符，CLI 单路输出最多 32 MiB；超过容量会显示实际大小和上限，不截断正文后标为完整。每次保存生成任务目录下的 `source/document-<revision>.md`，快照元数据保存在 `task.json`。Lark 原始读取结果另存为 `source/lark-read-<id>.json`。超过 64 KiB 的正文还会生成 `document-<revision>.parts/manifest.json` 和有序分段，每块最多 8000 UTF-8 字节，保留连续字节/字符范围与 SHA-256。后续 Discussion 和 Plan 核对原文及全部分块，按顺序读取完整材料，避免单行 XML 被工具输出截断；不重复在线读取。读取重试或方式切换不会迁移旧讨论会话。

读取失败分别显示容量超限、超时、网络或限流、CLI 启动/响应错误、XML 格式和本地存储问题。大小、上限、解析位置和错误码来自实际运行；原始凭据、正文与 CLI 错误输出不会被直接回显。

### Lark CLI 环境与故障恢复

Lark CLI 可用性以实际可执行文件和飞书 `user` 授权为准，只有 `bot` 可用时不能读取。`lark-shared`、`lark-wiki`、`lark-doc` Skills 缺失仅显示诊断提示，不阻断固定命令读取。CLI 或授权未就绪时，可恢复环境后重试，也可在讨论空闲时显式切换正文导入。

安装并完成当前用户授权：

```bash
npx @larksuite/cli@latest install
lark-cli config init --new
lark-cli auth login --recommend
lark-cli auth status --json
```

如需在其他 Agent 任务中使用 Lark 操作指导，可选安装相关 Skills：

```bash
npx skills add larksuite/cli -y -g
```

可通过 `PROJECT_FLOW_LARK_CLI_BIN` 指定 `lark-cli` 的绝对路径。授权链接由用户本人打开确认，凭据保存在 CLI 环境中。状态预检通过后仍需实际文档权限；内嵌表格可能需要 `sheets:spreadsheet:read`，缺少时记录未读项，不自动扩大权限。

读取失败可单独重试，并保留已有材料和讨论会话。页面区分 Lark 凭据访问、Codex 认证及文档登录或权限问题。正文为空、截断或正文章节缺失始终阻断材料门禁；附件按当前策略处理。服务执行固定的只读命令，导入只写本地任务材料，读取器不会自动切换或扩大授权。

## Git 安全边界

Worktree 阶段可在创建前重新选择基准分支，支持主仓库的本地分支和远端跟踪分支。切换后先重新执行 dry-run，成功才保存选择与预检结果；失败保留原基准。分支列表可刷新，不自动 Fetch。已有 Worktree、已存在的目标目录或目标分支不允许更改创建基准。

创建步骤：

1. 在 Worktree 阶段选择“Worktree 基准分支”；需要重新读取仓库中的分支列表时点击“刷新分支”。
2. 等待切换成功提示，核对下方基准、目标分支、目录和真实 dry-run 输出。
3. 点击“创建 Worktree”。如需复用已有目录，改用“或选择已有 Worktree”，校验后再绑定 Plan。

远端跟踪分支反映本地已获取的提交，刷新列表不会更新远端代码。新 Worktree 基于所选分支的已提交内容，主仓库未提交的修改不会随之复制。

内置 Worktree provider 会：

- 校验 Git 根目录、当前分支、基准 ref 和未完成 Git 操作。
- 展示当前主仓库状态和已有 Worktree。
- 先输出 dry-run，再执行 `git worktree add`。
- 创建后核对 Worktree 根、分支和 HEAD。
- 仅在 Profile 开启时初始化并验证 Submodule。

它不会：

- Fetch、Pull、Push 或 Merge。
- 切换主仓库分支。
- 修改 Git config。
- 删除或覆盖已经存在的 Worktree。
- 自动提交代码。

控制台的 Stage / Commit 操作也有独立门禁：人工验收通过后，用户逐项选择文件。Stage 会重新读取文件列表和 Git 状态指纹，只执行 `git add`，不会创建 Commit；Commit 会再次校验并只提交选中项。如果状态发生变化或所选路径已失效，操作会被拒绝并要求重新确认；未选文件继续保留在 Worktree。

## 本地服务安全

- 只监听 `127.0.0.1`。
- 拒绝非 localhost Host。
- 修改类 API 需要当前服务生成的会话令牌。
- 上传和请求体有大小限制。
- 反馈截图仅支持 PNG、JPEG、WebP，一次最多 6 张、单张最多 4 MB、总计最多 8 MB。
- 反馈截图保存在 `.runtime/<project-id>/tasks/<task-id>/feedback-images/`，标准模式通过 Codex CLI `--image` 读取，快速模式通过 App Server `localImage` 输入读取；不复制到 Worktree，也不会进入 Commit。
- Codex 阶段使用明确的 read-only 或 workspace-write sandbox。
- 需求网页、文档和粘贴内容一律按不可信输入处理。

这个工具会在用户点击授权后运行 Codex、创建 Worktree 和执行 Commit。使用前仍应检查 Project Profile、目标仓库和 Worktree 路径。

## 测试

运行完整测试：

```bash
python3 -m unittest discover -s tests -v
```

补充语法检查：

```bash
node --check app.js
python3 -m py_compile \
  hub.py \
  server.py \
  codex_connections.py \
  source_reading.py \
  lark_source.py \
  scripts/create_git_worktree.py \
  skills/project-flow-setup/scripts/configure_project.py
```

测试覆盖控制器门禁、任务队列、归档恢复、Git 指纹、人工验收、Commit、返修、后台执行 Thread 复用、Codex App 人工聊天隔离、快速模式、旧任务迁移、Profile 校验、配置脚本，以及通用 Worktree provider。

文档读取测试覆盖正文与来源校验、附件策略、读取方式与项目默认值、固定 CLI 命令、取消与超时、讨论恢复及规划门禁；另有 Ask 会话恢复、具体错误展示和返修断点验收测试。Lark / Codex 读取使用模拟结果，前端测试检查界面逻辑；这些测试不替代真实账号、凭据环境、浏览器或跨机器端到端验收。

## 常见问题

### HTML 文档支持蓝图绘制吗？

标准需求的 Plan 生成会要求 HTML 包含内联 SVG 逻辑蓝图。默认采用暖米白文档与深森林绿点阵、大网格画布；紧凑矩形节点包含状态小标签、职责标题和 1–2 行说明，按实际阶段、职责归属或前后关系分区，以正交连线、箭头和分支标签说明关系，避免大菱形流程图。图下提供完整文字等价说明，以及节点职责、边界和对应验收项。

蓝图支持离线查看；320px 窄屏下正文不横向溢出，蓝图可单独原生滚动，打印使用白底完整图。HTML 预览的 CSP 禁止脚本，因此只使用可用的原生控件和锚点，不添加无效的缩放、拖拽或全屏按钮，不需要安装图表库。

可直接打开 [蓝图样式示例](docs/examples/plan-blueprint.html) 查看效果；示例展示控制台的方案验收过程，实际生成时绘制的是各自需求的业务逻辑。更新服务后，新增的标准 Plan 生成会采用这套要求；已落地的 HTML 不会自动改写。轻量直改仍跳过完整 Plan 和 HTML。

### 正文已保存，页面仍提示无法讨论怎么办？

先确认保存的材料显示正文覆盖完整、没有缺失正文章节；附件必读时还需补齐全部未读附件和引用。若刚切换读取方式，须重新读取或保存材料。若服务已更新且材料已经就绪，但旧标签页仍显示过时提示，先保存导入草稿，再刷新页面（macOS：`⌘R`），然后点击“使用材料”；重新读取文档不会更新旧页面中的脚本。

若仍有读取错误，展开“查看真实状态记录”核对具体原因。Codex 认证缺失、Lark 钥匙串访问失败和文档权限不足需要分别处理，不能仅凭“读取失败”判断为飞书未登录。

### 为什么最多只有八个后台任务？

默认并行数是 8，避免多个 Codex 和 Git 操作无限制抢占本机资源。通过 `PROJECT_FLOW_CONCURRENCY` 可调整为 1–8；使用 Project Hub 时，还会受全局并发上限 16 的限制。

### Profile 已存在，配置脚本拒绝写入怎么办？

先比较 dry-run 输出与已有 Profile。只有确认需要替换时才使用 `--force`，脚本默认不会覆盖已有配置。

### 服务重启后任务还在吗？

在。任务记录位于 `.runtime/<project-id>/tasks`。重启时正在运行的阶段会变成 `interrupted`，已有 Worktree 改动不会被清理。

### Codex 提示缺少环境变量，反复重试仍失败怎么办？

未配置连接文件时，后台和人工聊天沿用服务启动时的 Codex 环境，界面只显示默认环境，不提供无效的登录切换选项。

需要单独配置后台或桌面连接时，可使用 `.runtime/codex-connections.json` 的 v2 格式。连接可以只有一条，也可使用多个自定义 ID；`backgroundConnection` 单独决定后台连接，桌面仅展示配置了打开方式的连接。已有的双入口配置通过兼容适配器继续支持。配置示例、凭据处理及入口要求见 [Codex 连接配置](docs/codex-connections.md)。

人工聊天保存实际连接 ID，再次打开沿用绑定；连接不可用时显示原因，不自动改用另一个账号。凭据只注入对应子进程，不写入任务记录或日志。

如果错误包含 `Missing environment variable`，请检查 Codex 当前 provider 的 `env_key`，并确保启动 DevConductor 的进程已导出这个变量。Hub 启动项目 Worker 时继承自身环境，Worker 再将环境传给 Codex；在另一个终端或 Codex App 中配置变量不会更新已经运行的 Hub。

等后台任务结束后，停止旧服务，再从已配置该变量的终端运行 `./start.command`，刷新页面后重试。旧服务仍在时，`start.command` 只会打开现有页面。密钥应通过环境变量提供，不要填进需求、Profile 或任务日志。具体配置见 [Codex 官方配置参考](https://developers.openai.com/codex/config-reference/)。

控制台会保留 Codex JSON 失败事件及 stderr 的具体原因；失败后仍可展开“查看真实状态记录”查看该阶段日志。

### 快速模式为什么更快？

轻量入口在完成只读核实和确认后省去完整 Plan/HTML；快速实施复用后台执行 Thread。两种执行模式都自动完成独立 Review，相关问题继续定向返修，通过后进入原定验收或 Commit 阶段。

### 不打开 Codex App 还能使用吗？

可以。标准流程继续使用原有 `codex exec`。选择快速模式时，服务会自动创建或恢复后台执行 Thread；“打开 Codex App”使用另一个独立人工聊天，即使完全不打开也不影响执行流程。

### 会自动 Push 或合并吗？

不会。当前流程最多执行本地 Commit，Push 和 Merge 不在控制台授权范围内。

### 可以不让控制台执行 Commit 吗？

可以。你可以人工提交，然后点击“确认已人工提交”。控制台只记录当前 HEAD，不会再次执行 Git Commit。

## GitHub 发布前检查

本地 Project Profile 通常包含机器绝对路径，因此 `.gitignore` 默认排除 `profiles/*.json`，只提交 `profiles/example.json`。

建议发布前完成：

1. 确认只提交不含个人路径的 `profiles/example.json`。
2. 确认 `.runtime/`、上传文档、任务状态和日志没有进入 Git。
3. 搜索用户名、绝对路径、项目私有地址和内部 Skill 名称。
4. 补充合适的 `LICENSE`；当前工具没有替你选择开源许可证。
5. 在一个临时 Git 项目上重新执行 dry-run、Profile 生成和完整测试。

## License

尚未指定。发布到 GitHub 前请根据项目用途添加合适的许可证文件。
