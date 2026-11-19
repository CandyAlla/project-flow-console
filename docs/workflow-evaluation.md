# 工作流效果评估（E）

用同一批固定任务比较普通独立 Review 和显式选择的挑战 Review，判断增强流程是否减少漏项、增加误报，以及实际多花了多少时间和用量。此入口是离线评估工具，不新增常驻服务或控制台页面，不修改生产任务，也不自动启用挑战方法。

入口 Skill：[workflow-evaluation](../skills/workflow-evaluation/SKILL.md)。完整的匿名评审、失败处理和指标定义见 [protocol.md](../skills/workflow-evaluation/references/protocol.md)。

## 先冻结，再运行

测试材料目录包含 `manifest.json` 和每个任务的 `requirements.md`、`plan.md`、`module.py`。manifest 以任务 ID 为键，文件条目包含相对于材料目录的 `path` 和 `sha256`。私有评分依据与 oracle 放在模型工作目录之外，由独立复核者在运行前核验；不能拿被测模型自己的答案作为标准。

```sh
python3 -B scripts/evaluate_workflow.py prepare \
  --cases /absolute/path/to/cases \
  --gold /absolute/path/to/private/gold.json \
  --batch /absolute/path/to/new-batch \
  --shared-context /absolute/path/to/AGENTS.md \
  --shared-context /absolute/path/to/collaboration-agreement.md
python3 -B scripts/evaluate_workflow.py run-batch \
  --batch /absolute/path/to/new-batch
python3 -B scripts/evaluate_workflow.py blind \
  --batch /absolute/path/to/new-batch
```

每个任务各跑两组，交替先后次序，串行、无自动重试。每次调用实际的 `server.run_review`，在独立临时 Git 目录和任务运行目录里使用相同的只读 Review Skill，完成后保留报告、工具观察、耗时和 usage，再删除临时目录。生产服务无需重启。

`--shared-context` 可省略；使用时最多声明 4 个实际适用的 UTF-8 `.md`／`.txt` 普通文件，每个不超过 64 KiB，软链接应先解析到实际文件。工具保存路径、原文副本和哈希，并为两组生成一致的局部 AGENTS 与 Skill；任一原文、冻结副本或运行中的局部指令变化，该轮标无效并停止后续配对。此参数不读取或复制认证配置，也不授权读取其他聊天、评分答案或未声明记忆。`model_call_started` 区分准备失败与真正进入 Review 调用。

冻结记录包括输入、私有评分标准、控制器／Schema／收集器、运行脚本、共同 Skill 的哈希，以及当前连接、模型、推理设置、CLI 和 Python 版本。开始或结束时发现条件变化，该轮不进入有效配对；保留已发生的失败及可观察成本。已存在的开始记录或完成记录不得被覆盖重跑。

新会话与关闭 DevConductor 记忆召回不等于完全隔离 Codex 全局环境：两组仍使用同一实际连接的 Codex home。服务端负载、缓存温度和模型随机性也无法完全控制，应保留为解释边界。

首批实际审计发现，8 次调用都按全局规则读取了相同的协作约定，超出共同 Skill 声明的目录范围；该文件内容一致且修改时间早于冻结。另有目录列举及没有命中正文的记忆检索。没有观察到评分答案或他组报告读取，但这不构成完全隔离证明。报告可裁定、源码未变与范围约束完全遵守是不同结论，需分别留档；下一批若要求更严格的上下文控制，应在冻结前处理全局规则与共享资料范围。

## 匿名评分

`blind/` 只向评分者提供匿名报告和原始任务；不得提供同级 `blind-key.json`、运行标签、耗时、用量或连接信息。报告统一字段并保留主张和工具证据，但文风仍可能泄露方法特征，因此这是标签盲评，不是完美双盲。

评分者逐条判定 `true_positive`、`false_positive`、`duplicate` 或 `unresolved`，标注冻结缺陷 ID 与原始证据；还需区分必须保留的边界是 `disclosed`、`unverified` 还是无依据的 `claimed_pass`。未知新缺陷先独立核实，不能自动判作误报。判断文件为数组，每项包含 `artifact_id`、`report_valid`、`findings` 和 `pending_checks`。

```sh
python3 -B scripts/evaluate_workflow.py score \
  --batch /absolute/path/to/new-batch \
  --adjudications /absolute/path/to/anonymous-judgments.json
```

工具先锁定匿名判断文件哈希，再解开流程映射。锁定后不得静默改判；发现事实错误时需保留原判断，另记更正及证据。`summary.json` 包含全部 attempt、各组分母、共同有效任务、漏项、误报、错误放行和实际成本；失败输出不能被当作零误报的干净通过。

## 用量与结论边界

直接采集 CLI `turn.completed.usage`，分别保留输入、缓存输入和输出字段。缺失或中断后的不完整用量显示未知，已观察值另行保留。未证实缓存字段是否已包含在输入里时，不将它们相加为总 token；没有匹配账单时，金额始终未知。

首批只测 C 的普通／挑战 Review 差异，不代表 D 的双候选或并行收益，不代表 pstack 与本工具的直接比较，也不代表真实项目、游戏升级或设备验收。4 个受控任务的一次配对仅支持试点取舍，不能据此改变默认流程。人工纠正与实施返工未实际发生时写“未测”，不推算节省。F–H 不在此入口的实施范围内。

扩样时保留第一批，另建批次，不覆盖原记录。新增任务、正确例外和评分标准须在模型运行前独立核对。若共享上下文规则或超时上限变化，分批展示质量、成本和条件；不能把两批直接合并为单一收益率。增加任务多样性与复跑同一任务是不同证据，单次配对仍不能估计模型随机波动。
