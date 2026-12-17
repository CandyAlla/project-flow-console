# Pawdoku 飞书审核接入服务

用户向「Pawdoku 版本PRD 审核助手」私聊 `审核 2.4.0 版本 PRD`，服务依次调用现有的冲突审核和 PRD 审核 Agent。第一阶段建立完整版本清单并检查需求之间及现有代码的冲突；第二阶段完整审核全部 PRD，合并同根因问题后用既有评论 Skill 发布。需求漏填 PRD、读取失败、内嵌材料未读和评论回执未知分别保留。

这是独立的 Python 标准库服务，不依赖 DevConductor 网页进程，不需要公共 HTTP 端口。飞书消息通过官方 CLI 长连接接入；Multica 只通过其官方 CLI 操作。

## 交付状态

2026-12-10 已实测：Multica 服务器旧应用能读取需求表字段、视图、3 条样本和一份 PRD 正文；新入口应用已启用，消息权限和事件发布预检通过。新服务本机 `doctor` 已核实实际应用和两个 Agent 的 Runtime。

同日已通过本机临时监听收到用户的“测试连接”，取得真实飞书回复 message_id；监听已退出。通过 PUZZ-1574/PUZZ-1575 实测创建两个 Agent 任务、第一阶段 JSON 上传、第二阶段接收附件、服务下载并校验结果；这些是协议验证，没有审核真实版本或发 PRD 评论。

独立快照读取器已在 Multica 服务器以旧应用身份执行：2.6.0 指定视图返回 26 条、8 个不同 PRD 链接、18 条无有效 PRD，rev=24248，最终 has_more=false。读取结果已下载核对集合和筛选。此结果是读取器验证；PRD 内容审核、评论和完整服务部署仍未进行。最终 doctor 会同时检查入口与读表 profile，须在配置齐全的服务器用户下运行；本机只有入口 profile，不能据此前入口预检推断服务器部署成功。

代码及本地模拟测试不能证明服务器已安装。服务器由管理员安装后，需完成下文真实版本、两阶段结果和评论回执联调。没有执行过整版业务审核时，不能把读表抽样视作全量验收。

## 应用与智能体

| 对象 | 标识 | 用途 |
|---|---|---|
| Pawdoku 版本PRD 审核助手 | `cli_ab903fdfeaba9bb0` | 消息入口与回复，独立 CLI profile `pawdoku-prd-bot` |
| Puzzle 飞书助手 | `cli_aa672929cb781c01` | Multica Runtime 已有的资料读取/评论身份，保留其配置 |
| 冲突 Agent | `e796509f-aaf7-49c6-928d-3c63e098f1b5` | 第一阶段 |
| PRD Agent | `3cc11ae7-581c-4227-b191-60b311a94d2a` | 第二阶段审核、统一评论 |
| Runtime | `00c3fbbe-0984-4d06-8297-2d44c9f7403e` | Codex (Multica Puzzle Server) |

接入进程使用 `pawdoku-prd-bot` 收发消息，使用 `reader_profile=Puzzle-robot` 在服务器直接读取版本需求快照；两个 profile 都必须可用。快照独立于 Agent 生成，阶段一结果必须包含相同 record_id/title/PRD 链接才能进入第二阶段。不能把入口应用覆盖到 `Puzzle-robot`，也不能认为本机已登录就等于服务器已配置。

## 管理员安装

1. 将交付压缩包解压到专用目录，例如 `/home/multica-puzzle/feishu-prd-bridge`。保留 `integrations/`、`tests/`、`docs/` 层次。
2. 在拟运行服务的同一 Linux 用户下准备 Python 3.10+、`lark-cli` 和 `multica`。不需要 pip 依赖。若已有飞书 CLI 使用 npx 包装，可在配置中把 `lark_command` 改为现有可用 argv 数组；不使用 shell 字符串。
3. 使用官方 CLI **绑定已经创建的入口应用**，新增命名 profile，不新建另一个应用：

   ```bash
   lark-cli config init --name pawdoku-prd-bot --app-id cli_ab903fdfeaba9bb0 --app-secret-stdin
   ```

   通过管理员已有的安全凭据输入渠道提供此应用的 App Secret；不要写进配置样例、聊天、脚本、命令行参数、压缩包或日志。CLI 自行管理凭据存储。核对 `lark-cli profile list`，保留旧应用及其默认配置。服务始终显式指定入口 profile。
4. 确认该服务用户的 Multica CLI 已登录正确的 Puzzle 工作区，具有调用上述两个 Agent 的权限。必要时由管理员运行 `multica login`。服务预检会检查实际权限与绑定，不会替换 Runtime。
5. 复制并编辑配置（以下从安装目录运行）：

   ```bash
   cp integrations/feishu_multica/config.example.json bridge-config.json
   chmod 600 bridge-config.json
   python3 -m integrations.feishu_multica --config bridge-config.json doctor
   ```

   `state_dir` 指定持久目录，勿用 `/tmp`。它保存批次、原消息 ID、工单 ID、JSON 结果及发送意图；它不保存 CLI 密钥。保持权限为服务用户独占。`allowed_sender_ids` 默认是入口应用创建者的 open_id，只接收授权用户的任务；添加同事时必须使用**同一入口应用下**的 open_id，不能复制旧应用下的 ID。默认只开私聊；群聊须配置 `allowed_chat_ids` 和入口机器人真实 `bot_open_id`，且必须 @ 机器人。
6. 确认 `doctor` 返回成功后，可先用限时测试模式只验证收发（不会创建审核任务）：

   ```bash
   python3 -m integrations.feishu_multica --config bridge-config.json probe --timeout 120
   ```

   看到 `READY` 后让授权用户发送 `测试连接`。程序收到消息并取得回复回执后输出 `PROBE_OK` 退出；超时输出 `PROBE_TIMEOUT`。正式前台启动：

   ```bash
   python3 -m integrations.feishu_multica --config bridge-config.json serve
   ```

   不与另一台机器同时运行同一入口应用的监听。已有事件流时先确认其用途，不强行停止。结束前台验证用 Ctrl+C，避免 kill -9。
7. 安装 systemd 用户服务：

   ```bash
   bash integrations/feishu_multica/deploy/install.sh "$PWD" "$PWD/bridge-config.json"
   systemctl --user enable --now pawdoku-prd-bridge.service
   journalctl --user -u pawdoku-prd-bridge.service -f
   ```

   脚本只安装本服务的 unit，先预检，不自动启动。长久在线需管理员按本机运维策略配置用户 lingering，例如 `loginctl enable-linger <服务用户名>`；该系统操作由管理员执行。无需启用 Multica 定时任务。

## 消息与任务契约

- `审核 2.4.0 版本 PRD` / `审核 2.4.0 PRD`：创建批次。没有指定版本不会猜最新版本。
- `进度` 或 `状态`：返回本会话最近 5 个批次。
- `帮助` 或 `测试连接`：回复用法，不创建审核任务或评论。
- 同一 `message_id` 的重复投递不会再执行。已有同版本未结束批次时返回其状态。不同版本串行处理，减少共享文档评论竞争。
- 接入服务先按原视图加版本条件读取全部页，保存 `bridge-source-snapshot.json`；版本/筛选不一致、分页失败或中途 rev 变化即暂停。第一阶段必须与此快照需求集合及全部 PRD 链接一致，生成 `bridge-conflict-result.json`；第二阶段接收该真实附件，沿用需求全集与代码 SHA，生成 `bridge-prd-result.json`。
- 每条需求和每份 PRD 必须有结果或明确缺项；第二阶段不能漏掉第一阶段 C 编号的处理记录。校验器检查来源、批次、集合覆盖、代码基线和评论回执格式，但不能替代业务审核质量评估。
- 评论由第二阶段既有 Skill 在汇总后统一发布，持久账本为服务器 `~/prd-reviews/pawdoku-batch-comments`，不要为每批换临时目录。事实冲突保持事实身份，材料缺失不冒充已确认问题。

## 联调验收

1. 用户在飞书搜索「Pawdoku 版本PRD 审核助手」，私聊 `测试连接`。应收到一条使用说明；重复消息投递不能重复回复。
2. 选择真实需要审核的版本，发送 `审核 X.Y.Z 版本 PRD`。此指令会发布真实审核评论。应先收到批次号，再看到对应冲突审核工单。
3. 对照需求表的指定视图与所属版本，核对所有 record_id、PRD 多链接和缺失项。全分页完成后才进入第二阶段。核对两个阶段同一代码 SHA、共享 PRD 映射，以及结果附件可访问。
4. 第二阶段结束后，飞书应回复需求/文档覆盖、缺项及评论投递统计；在对应 PRD 实际检查评论段落和 comment_id。Agent 的“完成”文字不能替代回执。
5. 检查重投消息、重启服务恢复查询、部分 PRD 无权限和评论回执未知的情况。未知写入不能自动重发；人工核对后才恢复。

## 状态、故障与恢复

```bash
python3 -m integrations.feishu_multica --config bridge-config.json status
systemctl --user status pawdoku-prd-bridge.service
```

任一 Multica CLI 请求失败会停止当前流程并保留状态，不自动重试。systemd 配置 `Restart=no`，避免把不确定提交变成重发循环。日志不打印密钥或完整原始凭据响应。管理员依据操作名、退出码/机器错误码和工单 ID 排查；网络故障不等于需要重新登录。

已确定工单 ID 的查询失败：先停服务、修复原因，再运行 `resume <批次ID>`，然后启动服务。该命令只恢复原工单结果查询，不新建任务。

```bash
systemctl --user stop pawdoku-prd-bridge.service
python3 -m integrations.feishu_multica --config bridge-config.json resume prd-<批次ID>
systemctl --user start pawdoku-prd-bridge.service
```

提交超时或提交中进程退出：状态为 `uncertain`。在 Multica 查找标题包含完整批次号的真实工单；确认工作区、负责人和正文范围后，用 `bind-issue <批次ID> <真实工单UUID>` 绑定。服务还会校验这些属性。不要重新发审核消息规避状态，也不要直接删数据库。

若确认远端根本未创建工单，或既有运行已失败且无法恢复，管理员须核对远端无活跃运行、PRD 评论投递情况，再用下列命令保留原因并释放队列：

```bash
python3 -m integrations.feishu_multica --config bridge-config.json retire prd-<批次ID> --reason '已核对远端工单和评论，具体原因……' --remote-checked --comments-checked
```

`retire` 不撤销远端运行，不发送消息或评论，不声称审核通过。对已知工单还会查询运行，存在未结束运行时拒绝结束。对提交后尚无工单 ID 的情况，只能依靠管理员确认远端实际情况，不能以一次列表查询无结果推断未提交。保留原批次后，可由用户明确发起新审核。

飞书通知回执未知：在持久数据库 notifications 表保留 `unknown`，服务不自动重发；先检查实际会话，避免把重复投递变成多条相同消息。审核结果和通知交付是分开的状态，结果文件仍可供核对。

## 升级与回滚

先停止此服务，备份 `bridge-config.json` 和整个 `state_dir`，替换专用安装目录的代码后运行测试、doctor，再启动。不要删除评论账本。回滚只替换此接入服务代码，保留持久状态，不能同时启动新旧两份服务。卸载时先 `disable --now` 此 unit，再删除本服务 unit 并 `daemon-reload`；不删除或重配任何飞书 profile、Multica Agent 或服务器 Runtime。
