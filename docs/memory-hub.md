# DevConductor 经验库、知识包与共享 Memory Hub

当前工作区将经验管理分成三个入口；这次界面整理尚未发布到正式版本：

| 入口 | 用来做什么 |
|---|---|
| 提炼本次经验 | 任务交付后，从代码、Commit、检查和验收证据中提炼值得留给后续任务的经验，等待人工审核 |
| 经验库 | 集中审核、保存、发布和管理各任务产出的经验，也可导入、导出知识包 |
| 本任务参考的经验 | 查看当前任务实际收到哪些已发布经验、为什么采用或不采用，以及落实证据 |

主流程是：**提炼本次经验 → 待审核 → 保留 → 单独发布 → 后续任务按需检索**。启用仓库经验的项目将项目专属条目保留到当前 Worktree；跨项目通用条目仍保留在控制台本地。保留、Git 提交/共享、发布可检索是独立状态，是否实际用上仍要到“本任务参考的经验”中查看。

经验库中的状态回答“这条经验现在能怎么用”：

| 显示状态 | 含义 |
|---|---|
| 待审核 | 尚未决定保留或忽略，不参与自动检索 |
| 已保留未发布 | 已保留到项目仓库或控制台本地，可管理和导出，尚未启用后续任务检索 |
| 已发布可检索 | 当前仓库版本已启用检索，或已发布到 Memory Hub；不保证每次都会匹配或采用 |
| 内容已修改，需重新发布 | 仓库正文或适用条件发生变化，原发布版本失效，重新确认发布前不参与检索 |
| 仓库状态待核对 | 已保留条目的仓库来源不可读取，保留历史内容但暂停写操作，不能据此认定当前版本未发布或已发布；待审和已忽略候选仍保留原审核分类 |
| 已忽略 | 已决定不保留，不参与自动检索 |
| 撤回后已保留未发布 | 停止后续正常检索，经验正文与历史使用记录仍保留，可再次发布；撤回仓库条目也是一项 Git 文件改动 |

“当前项目 / 跨项目通用”是独立的适用范围，不表示已经审核或发布。Skill 和自动化条目也只是建议；提炼、保留或发布经验都不会自动创建或执行 Skill、自动化任务。

## 项目经验随 Git 管理

项目仓库经验采用固定目录，Markdown 正文是内容来源，不再把数据库副本作为可独立编辑的正文：

```text
Doc/knowledge/
  README.md
  manifest.json
  entries/<可读主题名>.md
```

每条 Markdown 的 JSON frontmatter 保存稳定 ID、来源项目/任务/Commit、类型、适用与不适用条件、证据、保留状态和发布版本。文件名默认取可读标题，同名时补短编号；可手工改名，内部 ID 不变，旧纯编号文件名也可识别。同一 ID 出现在两个文件时会报冲突，不能靠复制文件创建新经验。发布绑定内容 Hash；单纯改文件名不影响发布，正文、条件或证据被编辑后显示需重新发布。文件损坏、项目身份不符、符号链接、写入版本冲突均明确报错，不静默覆盖。

| 维度 | 事实来源 | 含义 |
|---|---|---|
| 保留 | 仓库文件和审核状态 | 内容已写到本地 Worktree，尚不代表 Git 已提交或 AI 可检索 |
| Git 共享 | 文件、HEAD 和本地远端跟踪引用 | 未提交、本地已提交、远端跟踪引用包含该文件版本；仅反映本机已知引用，不是实时服务器确认 |
| 发布 | 仓库条目的发布内容 Hash | 当前版本允许后续任务检索；独立于 Git 提交/推送，不会自动提交或推送 |

项目 Profile 可选配置 `knowledgeRepository: {"enabled": true, "worktree": "/absolute/project-worktree"}`。`worktree` 必须属于 `repoRoot` 的同一 Git 仓库；只影响经验库与未绑定 Worktree 的任务，不修改项目开发根目录。未配置时，拉取到包含合法 manifest 的仓库即可自动发现，无需导入原机器的 task.json。

任务绑定了 Worktree 时，检索严格使用该 Worktree 的文件。旧分支没有经验目录、绑定路径不存在或来源条目删除时，不回退到其他分支的新版本。仓库经验直接进入控制台已有召回/提供/采用/验证记录；启用仓库经验的任务不再混入 Memory Hub 中无法区分分支的项目条目，跨项目 Team 经验仍按原规则检索。独立 Codex Memory Plugin 目前仍连接 Memory Hub，不会自动扫描这个目录。

保留项目候选会写入任务实际 Worktree。显式迁移接口 `POST /api/knowledge/migrate-project-knowledge` 只把已保留的项目专属经验写入配置目标根；迁移保留原候选历史，重复迁移幂等，不迁移待审/忽略/跨项目条目，不自动发布。首次关联遇到同 ID 不同内容，或来源任务忙碌时逐项报告失败；已关联仓库条目的后续编辑不会被重复迁移覆盖。正常 GET、刷新页面、Git 拉取不会触发迁移或修改文件。

仓库条目仍可导出知识包。已进入仓库的条目固定为项目专属；需要跨项目使用时应导出并按跨项目流程重新审核，避免把仓库发布和团队发布混为一谈。“撤回发布”、忽略或编辑只改变当前 checkout；要让同事获得该变化，仍需经过正常 Git 提交、推送与拉取流程。

Memory Hub 是 DevConductor 自带的轻量共享后端。它只负责保存和检索已经结构化的工程记忆；DevConductor 控制台、Codex Plugin、项目仓库和 Worktree 仍然彼此独立。

```text
DevConductor 工作流 ─┐
                    ├── HTTP + API Key ── Memory Hub ── SQLite
Codex Memory Plugin ─┘
```

两种入口共用同一套 Team、Project、Task、Scope 和 Memory ID。项目身份默认来自 Git `origin`，也允许在 Project Profile、添加项目界面或 `DEVCONDUCTOR_REPOSITORY_URL` 中覆盖。本机绝对路径永远不会参与共享身份。

## 一、什么会共享

默认召回范围是：当前用户的 private、当前 Task、当前 Git Project、当前 Team，以及已批准的 global 记忆。

适合保存：

- 稳定工程事实
- 已确认的架构或产品决策
- 可复用操作手册
- 已证实的踩坑与规避方式
- 稳定验收规则
- Skill / 自动化候选

不会自动上传：

- 完整聊天或 Codex Session
- `task.json`、`task-memory.json`、Plan 全文
- 源码仓库或未审核 Diff
- 本机绝对路径
- API Key、Token、账号信息
- 原始日志、截图或上传文档

对于使用 Memory Hub 的条目，DevConductor 中“保留到本地”只保存本机审核结果；必须再次点击“发布供后续任务使用”才会写入后端。已忽略的条目重新保留后，仍需单独发布才能供后续任务检索。跨项目通用条目也遵守这条规则。项目仓库条目按上节的文件发布版本管理。Codex Plugin 的 `memory_capture` 也只应在用户明确授权后调用；未完成审核时使用 `memory_publish_candidate`，候选不会参与普通召回。

已经发布到 Memory Hub 的经验可以在任务经验卡片或“经验库”点击“取消共享”。取消不是删除数据库记录，而是将远端状态从 `active` 改为 `deprecated`；只有 Memory Hub 确认成功后，本地界面才会清空发布标记，并保留原 Memory ID 和取消时间。条目回到已保留未发布，不再参与正常召回，但可以从原条目重新发布，并复用同一个 Memory ID。

## 二、本机模式

直接运行：

```bash
python3 memory_hub.py
```

默认地址与文件：

```text
http://127.0.0.1:4328
.runtime/memory/memory.db
.runtime/memory/api-key
```

`start.command` 会自动启动本机 Memory Hub；如需连接已有远端后端，可关闭自动启动：

```bash
DEVCONDUCTOR_MEMORY_AUTOSTART=0 ./start.command
```

本机首次启动会生成权限为 `0600` 的 API Key 文件。数据库、WAL、Key 和真实记忆都在 `.runtime`，已被 Git 忽略。

## 三、团队共享模式

团队部署只运行 `memory_hub.py`，不要把 `hub.py` / `server.py` 控制台公开给其他电脑。建议在受控服务器上让 Memory Hub 继续监听回环地址，再通过带 TLS 的反向代理或私有网络入口访问。

```bash
export DEVCONDUCTOR_MEMORY_API_KEY="replace-with-a-long-random-team-key"
export DEVCONDUCTOR_MEMORY_DB="/srv/devconductor-memory/memory.db"
python3 memory_hub.py --host 127.0.0.1 --port 4328
```

如果直接监听非回环地址，服务会强制要求 `DEVCONDUCTOR_MEMORY_API_KEY`。HTTP 本身不提供 TLS；不要把明文端口直接暴露到互联网。

同事的 Profile 使用相同后端和 Team ID：

```json
{
  "repositoryUrl": "https://github.com/team/game-client.git",
  "memory": {
    "enabled": true,
    "endpoint": "https://memory.example.com",
    "teamId": "game-studio",
    "apiKeyEnv": "DEVCONDUCTOR_MEMORY_API_KEY",
    "maxItems": 8,
    "maxChars": 6000,
    "timeoutMs": 1500
  }
}
```

每台电脑单独设置 Key，禁止把 Key 写入 Profile：

```bash
export DEVCONDUCTOR_MEMORY_API_KEY="same-authorized-team-key"
export DEVCONDUCTOR_MEMORY_USER_ID="stable-member-id"
```

当前轻量版使用一个后端 API Key 作为服务访问门禁，并以 `teamId` 作为逻辑查询命名空间；`teamId` 本身不是安全授权边界。一个后端实例建议只服务一个互信团队。需要多租户、逐成员撤权、审计或 SSO 时，应在反向代理或后续认证层扩展，不要把一个团队 Key 发布到公共仓库。

## 四、Git 项目身份

以下地址会得到同一个 `projectKey`：

```text
git@github.com:Team/Game.git
ssh://git@github.com/Team/Game.git
https://github.com/team/game.git
→ github.com/team/game
```

添加项目时，控制台默认运行只读的 `git remote get-url origin`。如果 origin 指向镜像、Fork 或公司代理地址，可以填写“共享项目 Git 地址”覆盖。没有 origin 且没有覆盖时，共享记忆保持关闭，本地流程照常工作。

## 五、Codex Plugin

Plugin 位于：

```text
plugins/devconductor-memory
```

它包含：

- `SessionStart`、`UserPromptSubmit`、`PostCompact` 的限量自动召回 Hook
- `memory_search` / `knowledge_search`
- `memory_read`
- `memory_capture`
- `memory_publish_candidate`
- 写入门禁与数据边界 Skill

安装或从本仓库加载 Plugin 后，在启动 Codex 前设置：

```bash
export DEVCONDUCTOR_MEMORY_ENDPOINT="https://memory.example.com"
export DEVCONDUCTOR_MEMORY_API_KEY="replace-with-your-team-key"
export DEVCONDUCTOR_MEMORY_TEAM_ID="game-studio"
export DEVCONDUCTOR_MEMORY_USER_ID="stable-member-id"
```

如果一个本地 checkout 的 origin 不适合作为共享身份，可额外设置：

```bash
export DEVCONDUCTOR_REPOSITORY_URL="https://github.com/team/game-client.git"
```

Hook 失败、超时或后端不可用时会静默退化，不会阻塞 Codex。需要确认是否实际召回时，主动调用 `memory_search`。

## 六、经验的两种适用范围

控制台中的经验按用途分为两种范围。项目“经验库”可按范围筛选；首页“经验库”分别展示跨项目通用经验和每个已接入项目的专属经验，项目页签只展示该项目专属的知识：

| 使用范围 | 适用内容 | 发布到 Memory Hub 后 |
|---|---|---|
| 当前项目（`project`） | 当前项目的事实、架构或产品决策、配置约定、验收规则 | `project`，供同一规范化 Git 项目召回 |
| 跨项目通用（`cross-project`） | 已有证据支持、可以复用的方法、手册、踩坑和验收经验 | `team`，供同一 Team 的所有项目召回 |

AI 提炼默认使用 `project`，只有证据支持跨项目复用时才生成 `cross-project`，并说明适用环境和前提。旧候选中的 `global-candidate` 兼容为“跨项目通用”；不改写已有运行数据，也不自动改变审核或共享状态。这里的跨项目通用表示同一 Team 内复用，不表示公开发布到所有团队。

使用范围、审核、Git 共享和发布分别记录：

- **使用范围**：候选可选择当前项目或跨项目通用；已入仓库条目固定为项目专属。Memory Hub 条目已发布时，先取消共享再修改范围。
- **审核状态**：`pending`（待审核）、`approved`（已保留）、`ignored`（已忽略）。项目仓库启用后，保留项目条目会写入经验文件；跨项目条目更新本地运行态。
- **Git 共享状态**：根据工作目录、HEAD 和已有远端跟踪引用显示；保留或发布不会自动提交、推送。
- **发布状态**：单独发布成功后才可进入后续检索。仓库条目由内容 Hash 绑定发布版本，撤回也写回文件；Memory Hub 条目取消共享须确认远端已停用。

经验库提供“全部 / 待审核 / 已保留未发布 / 已发布可检索 / 已忽略”状态筛选。需要后续任务能检索的经验，应查看“已发布可检索”；已保留但未发布的条目仍需单独发布。

日常审核直接使用卡片上的保留、发布或取消共享操作。类型、Skill / 自动化建议、导出选择与共享 ID 放在卡片的“更多：类型、建议与导出”中，按需展开。

任务归档不会冻结知识维护。已归档任务的候选仍可审核、调整范围、发布、取消共享及导出，不需要先恢复任务；这不代表可以重新执行已归档任务的开发阶段。

Memory Hub 与 Codex Plugin 仍保留更完整的底层 Scope，用于已有 API 和插件场景：

| Scope | 可召回范围 |
|---|---|
| `private` | 同一 Team 下当前 `userId` |
| `task` | 当前 Project + Task |
| `project` | 同一规范化 Git 项目 |
| `team` | 同一 Team 的所有项目 |
| `global-candidate` | Memory Hub 的候选用途，不进入普通召回；不同于控制台旧候选的兼容映射 |
| `global` | 同一后端中已批准的全局知识 |

Memory 状态：

- `candidate`：待审核，不召回
- `active`：已批准，可召回
- `deprecated`：已取消共享或废弃，不召回；从原候选重新发布时可恢复为 `active`

## 七、导出通用知识包与导入

知识包适合让没有连接同一 Memory Hub 的人阅读、交给 AI，或导入自己的 DevConductor。导出与导入是本地操作，无需 Memory Hub 连接或共享凭证；没有 Git origin 或未启用 Memory Hub 的项目也可使用。

### 导出

在“经验库”筛选适用范围，展开卡片的“更多：类型、建议与导出”，从已保留条目中勾选需要交付的知识，再展开“导入 / 导出经验”导出 ZIP。任务是否归档、条目是否已经共享，不影响已保留条目的导出资格。ZIP 中包含：

| 文件 | 用途 |
|---|---|
| `knowledge.md` | 直接阅读，或作为材料提供给 AI |
| `knowledge.json` | 导入其他 DevConductor，保留结构化知识与来源 |

两个文件包含知识类型、使用范围、正文、适用环境、不适用范围、直接证据和原始来源。不包含原发布 Memory ID、连接凭证或本机绝对路径。知识包不会自动上传、发消息或替接收方发布；导出前应确认所选内容适合交给接收方。

### 导入

1. 在首页“经验库”展开“导入 / 导出经验”，在“导入到项目”中选择接收项目，再选择此前导出的 ZIP 或其中的 `knowledge.json`；项目分类页签默认选择对应项目。也可进入项目内部的经验库，展开“导入 / 导出经验”直接导入。
2. 条目写入目标项目的独立本地知识清单 `.runtime/<project-id>/knowledge-library.json`，不创建开发任务；所有导入条目都是 `pending`，且没有共享发布状态。
3. `project` 条目绑定所选目标项目，仍保留原项目和任务等来源信息；`cross-project` 条目保留通用范围。
4. 完全重复的条目跳过；同一来源的内容发生变化时，保留为新的待审版本，不覆盖已有审核结果。
5. 对照接收方的版本、依赖、配置和适用环境进行审核，再决定保留、调整范围、忽略或发布。跨项目通用条目发布后进入接收方 Team 的召回范围。

导入不继承原作者的审批、共享授权或验收结论。来源与证据用于核查，不能证明这些方法已经在接收方项目中生效。Markdown 可单独阅读或交给 AI，结构化导入使用 ZIP 或 JSON。

## 八、备份与 GitHub 边界

停止 Memory Hub 后备份 SQLite 文件及其所在目录：

```text
/srv/devconductor-memory/memory.db
```

如果服务仍在运行，使用 SQLite 在线备份机制或同时处理 WAL，不要只复制主 `.db` 文件。

可以提交到 `project-flow-console` GitHub 的内容：Memory Hub 源码、Plugin、Schema、示例 Profile、部署文档和测试。

不能提交的内容：真实记忆数据库、WAL、API Key、任务运行态、Profile 中的个人绝对路径、Codex Session、日志、截图和私有项目地址。默认 `.gitignore` 已排除 `.runtime/`，发布前仍应执行一次敏感信息检查。

## 九、健康检查

Memory Hub 健康检查不返回数据或密钥：

```bash
curl --fail http://127.0.0.1:4328/health
```

DevConductor `/api/health` 会显示当前项目的 `repositoryKey`、Memory endpoint、Team ID 和是否已找到 API Key，但不会返回 Key 内容。

## 十、本任务参考的经验（当前工作区，未发布）

这部分描述当前工作区新增的控制台能力；不是正式版本已发布、真实任务已完成设备验收或共享服务已验证的声明。旧任务不补造历史使用结论，未记录的阶段显示“此前未记录使用明细”。本任务生成的候选与本任务使用过的共享沉淀分别保存，重新提炼候选不会清掉使用记录。

### 在哪里查看

任务详情的“本任务参考的经验”入口显示每条经验的当时原文和版本、实际提供轮次、处理原因、具体行动、关联的 Plan / 文件 / 检查 / 人工用例，以及当前落实状态。提供给 AI、AI 声明采用和证据已核对是不同状态。“经验库”中的条目也可反查参考过这条经验的任务，并跳到对应使用记录；只统计当前控制台可访问的任务，同一任务的重复轮次不会计成多个采用任务。

| 要回答的问题 | 可以查看的记录 |
|---|---|
| 这一轮有没有拿到经验？ | 召回结果与实际请求记录；未启用、无命中、服务失败、未提供分别记录 |
| 拿到的是哪一版？ | 固定的沉淀原文、来源 Memory ID、内容版本摘要 |
| 为什么用或不用？ | 行动、背景参考、不适用、冲突或尚待判断，以及具体原因 |
| 用在了哪里？ | 稳定的 Plan 条目引用、仓库文件位置、自动检查 ID、人工用例 ID |
| 有没有落实？ | 当前产物核对、实际执行记录、独立 Review 或人工核对，以及仍待完成的验证 |

召回命中不等于已提供：长度预算外的条目、提交前取消或启动失败不能据此记作 AI 已收到。控制台在请求边界保存真正送出的上下文；后台请求未成功提交时，不接受模型输出替它补造提供记录。成功提交后再取消的轮次仍保留“已提供”事实和取消状态，不据此判断已采用。没有这条链路的外部 Codex Plugin、手动粘贴或其他工具的使用，不计入本闭环。

### 处理和状态的含义

AI 对实际提供的条目返回结构化 `knowledge_usage`。`usage_id` 由控制台分配，AI 不能生成来源身份。已采用的行动会随任务继续传入后续阶段，即使本轮关键词未命中也不会自动消失。

| 显示 | 含义 |
|---|---|
| 待判断 / 声明采用，待核对 | 尚未说明如何处理，或声明缺少可以核对的关联证据 |
| 作为背景参考 / 不适用 | 有明确说明，不据此添加强制测试或审批 |
| 与当前事实冲突 / 适用性待核对 | 保留冲突或信息缺口，不能视为已经落实 |
| 拟采用 | 已进入方案意图，尚不能证明实现存在 |
| 落实证据已核对（汇总计数） | 关联产物已有核对依据；条目仍可能处于“待验证”，不自动代表设备或运行验证通过 |
| 待验证 | 仍有未运行、跳过或尚未提交人工结果的关联检查 |
| 验证通过 | 该条关联的落实证据和所需验证已满足当前判定条件 |
| 检查未通过 | 当前存在检查或审查发现，需要修复或重验 |
| 证据已变化，待复核 | 关联 Plan、文件、用例或来源版本变化，旧结论不能继续直接沿用 |

独立 Review 返回 `knowledge_review`，逐条说明证据支持的范围。文件存在、AI 声称已完成、进程退出码为零、只写了方案或只新增测试文件，都不能单独证明落实。自动检查必须能对应实际执行及结果；人工用例沿用原任务验收流程，由用户提交结果。快速模式明确没有独立 Review，执行者自检不能冒充独立审查。

界面允许用户核对具体条目的产物证据并填写说明。该操作针对当前证据版本，不替代关联真机或人工用例的实际验收；相关产物改变后，旧核对结果失效。沉淀不扩大任务授权，也不因为被召回就要求额外编译、Unity 运行或真机检查。

只要求人工验证的行动，可以凭真实关联用例进入验收。核对用例定义不会计为已落实；原验收结果实际通过后才完成该行动。独立 Review 明确留下的关联待验项全部通过后，状态自动收敛，仍保留当时的审查记录。

### 阶段覆盖、门禁和兼容

控制台闭环覆盖问答、讨论、Plan、普通和快速执行、独立 Review、验收返修、Bugfix、阻塞复查以及沉淀提炼。只读阶段只记录其允许范围内的判断和行动意图，不能产生实施通过结论。沉淀提炼仍是只读阶段，参考历史经验不代表获得编辑 Skill、创建自动化或发布知识的权限。

已经纳入批准方案的必要行动缺少落实依据时，完成判定会保留缺口；需要人工验证的事项进入原有验收流程继续待验。是否阻止提交仍结合原有必测和验收规则，背景参考与不适用条目不增加门禁。共享服务失败单独记录，既有行动和证据继续保留；失败不等于“没有适用沉淀”或“已全部通过”。

返修追加新轮次，保留旧快照、决定和证据。关联内容改变后，需要重新核对受影响的证据；同名检查或相同人工用例 ID 不足以继承通过。新来源版本或已知撤回保留历史原文，并提示核对影响。控制台只知道本次访问或本机发布操作观察到的来源状态，不把尚未从远端检查到的变化说成已获知，也不自动替用户裁决冲突。

静态结果 Schema 允许旧记录省略 `knowledge_usage`、`knowledge_review` 和 `manual_cases.case_id`。新请求在有实际提供的沉淀或继承行动时，控制台用请求专属 Schema 要求对应字段和稳定人工用例 ID；没有这类上下文时从请求 Schema 中移除这些字段，兼容原有任务和原生严格结构化输出。请求与结果校验使用同一份有效 Schema，后台还会检查来源 ID 和证据引用，不能仅依赖 JSON 字段齐全判断闭环通过。

使用台账、提供记录和证据版本属于本地任务运行数据，不随候选发布自动上传，也不写入知识导出包。发布或撤回知识仍沿用前述人工操作边界。
