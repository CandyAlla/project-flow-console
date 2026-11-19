# Android 回流残局核心验收准备

这是显式选择的开发包测试工具，不接入或改变任务默认流程，不替代原 Appium/Mobile MCP。保留现有 `device_logviewer.LogViewerSource` 的设备、包和用例边界校验。CLI 的操作成功仅表示采集成功，不会把整个任务标为通过。

## 当前能力与前置

安装包须包含 `UNITY_ANDROID && DEVELOPMENT_BUILD` 下的 `ReturningUserAcceptanceDebug` 入口，具有可用的 `run-as`；测试手机保持解锁。现有商店式/非 debuggable 包不能被此脚本直接补成开发包。`probe` 只读，失败不会停止 App、建目录或写存档；它会明确提示需要同签名 Debug-Dev 包。不能通过卸载或清数据解决签名不匹配。

仅支持明确指定的 Android 真机，包固定为 `com.pawdoku.puzzle.game`；拒绝已识别的模拟器。先用正常操作建立一份有效、已操作、未提交的主线残局；不要使用任意拼接的 snapshot 或移植其他题目的玩家操作。工具不创建游戏样本、不改系统时间。`arm` 会明确持久切换回流测试的 B/C 组，不触发正式入组或曝光；`disarm` 只撤销测试控制，原分组须在本轮结束后通过完整备份还原。安装版本号本身不能证明包含测试入口。

回流窗口按真实 pause/resume 触发：`arm` 后 host 返回桌面再恢复游戏；开发入口只将这一回流的 elapsed 时间精确替换为指定毫秒数。实际保存后的 generation/absence 回执必须与请求一致。这是受控时间测试，不能宣称现实中已等待24或48小时。

## 命令顺序

从 ProjectFlowConsole 根目录执行。所有输出目录须未存在；每轮单独保留证据，不并发运行同一手机的测试工具。LogViewer 需已启动并支持 `ownedCaptureApi=1`；示例端口按本机真实服务填写。

```sh
python3 scripts/returning_acceptance.py --device R58Y6152TMJ probe
python3 scripts/returning_acceptance.py --device R58Y6152TMJ backup --backup-dir .runtime/returning-original
python3 scripts/returning_acceptance.py --device R58Y6152TMJ enable --backup-dir .runtime/returning-original
python3 scripts/returning_acceptance.py --device R58Y6152TMJ inspect --backup-dir .runtime/returning-original --evidence-dir .runtime/returning-inspect --logviewer-url http://127.0.0.1:8775
```

`backup` 在 `force-stop` 后保存内部实际存在的 `files`、`shared_prefs`，以及外部 `/sdcard/Android/data/com.pawdoku.puzzle.game/files`。包括 MMKV 数据及 CRC、完整题目/操作、跨键 owner 状态；仅有空目录或只有外部文件不能算完整。每个 tar 成员均计算 SHA-256；manifest 绑定设备、包、UID、系统 build fingerprint 和 APK 哈希。文件不打印 token，私有 manifest 为0600。`enable` 只允许在 App 仍停止时写入；随后 `inspect` 启动 App，让入口注册。

从 `inspect` 的 `response.state.raw.activeSnapshotJson` 获取原题的准确 `SelectionId`。例如 B 组正好24小时：

```sh
python3 scripts/returning_acceptance.py --device R58Y6152TMJ arm --backup-dir .runtime/returning-original --evidence-dir .runtime/returning-b24 --logviewer-url http://127.0.0.1:8775 --group 2 --absence-ms 86400000 --expected-selection-id ORIGINAL_SELECTION_ID
```

`arm` 先采集 before，获得入口确认后才执行 HOME/resume，再有界等待实际回流落盘和页面稳定。无响应、未消费时间、异步未完成、身份变化或日志不完整都返回 `incomplete`。B 的三个边界值是 `86399999/86400000/86400001`；C 是 `172799999/172800000/172800001`，group=3。每个边界从独立还原的有效原样本开始；上一轮已清档的样本不能直接用于下一轮。

## 中断与恢复

在 `arm` 增加 `--checkpoint after_prepared` 等值。入口同步 MMKV，写出 checkpoint 请求证据，再杀当前进程。host 必须证实 checkpoint 中的旧 PID 已退出；仅存在 `checkpoint-hit.json` 不算中断。同步失败或进程仍存活时拒绝证明该边界，不通过额外 `force-stop` 掩盖失败。

支持的阶段：`after_intent`、`after_prepared`、`after_publication_marker`、`after_linear_state`、`after_selection_lock`、`after_linear_config`、`after_legacy_journal`、`after_clean_intent`、`after_snapshot_publish`、`after_enter_count`、`after_delivered`、`after_acknowledge`。

这些点是 **MMKV 同步之后的进程中断**，不涵盖断电、MMKV 原生写入内部中断、所有 OpenLevel 内部 owner 写点。`after_snapshot_publish` 在整个 `PublishReturningSnapshot` 返回后，不能宣称覆盖其 sidecar 与 active snapshot 两次写入之间。

```sh
python3 scripts/returning_acceptance.py --device R58Y6152TMJ checkpoint --backup-dir .runtime/returning-original --evidence-dir .runtime/returning-checkpoint --logviewer-url http://127.0.0.1:8775 --arm-id ARM_RESPONSE_ID
python3 scripts/returning_acceptance.py --device R58Y6152TMJ recover --backup-dir .runtime/returning-original --evidence-dir .runtime/returning-recovery --logviewer-url http://127.0.0.1:8775 --arm-id ARM_RESPONSE_ID
```

`recover` 验证匹配的同步证据及旧 PID 死亡后启动新进程，核对新 PID，再等待同一受控回流完成并保存首次恢复状态。之后才执行 force-stop，确认第一次恢复的 PID 已退出，再启动第二个新进程、等待稳定、保存第二次状态及 `recovery-processes.json`。三个 PID 必须各不相同；任何查询断连或退出证据缺失都不算成功。它不自动建立新的回流资格。不得把两次相同 inspect 当作两次中断恢复。

## 恢复原始数据

```sh
python3 scripts/returning_acceptance.py --device R58Y6152TMJ disarm --backup-dir .runtime/returning-original --evidence-dir .runtime/returning-disarm --logviewer-url http://127.0.0.1:8775
python3 scripts/returning_acceptance.py --device R58Y6152TMJ restore --backup-dir .runtime/returning-original --preserve-current .runtime/returning-before-restore
```

只接受本工具完成的 manifest，设备/包/APK/UID/build 必须匹配；升级后的 APK 不允许假定存储兼容而直接覆盖。恢复前完整验证 tar（拒绝绝对路径、路径穿越、链接、重复成员、特殊设备文件、异常根目录、截断及 hash 不符），再停止 App，并先保存当前完整状态。还原仅针对列出的明确存储目录：临时目录提取及 hash 核对后，将整个当前目录移到保留目录，再置换原目录，原备份不存在的存储目录也不能留下本轮残留。置换后重新核对成员清单/hash。

不卸载、不清缓存、不删除唯一备份。跨内部/外部目录的置换并非文件系统全局事务；失败时 App 保持停止，并保留 host 当前快照、原备份、设备隔离目录和 `restore-progress.json`。不要启动混合状态，应根据进度或保存的当前快照恢复。

## 判定边界

脚本中的 `verify_states(before, after, expected, context=...)` 使用原始 hook 状态，`context` 必须包含明确 `device/package/backupId/armId/group/absenceMs/expectedSelectionId` 及 owned LogViewer `capture` 证据；恢复还需匹配的 `checkpoint` 与 `recoveryProcesses`，before/after 使用两次冷恢复后状态。Linear 降难另需从原样本独立记录完整 `expectedReturningEvaluation`（含原身份、线、尺寸、rank/tier、普通题标记、预计耗时和穷尽上下文）。返回 `passed/failed/incomplete`，缺证据绝不通过。此函数是核心子断言，不是全任务结论。

- B：原完整题目、身份、变换、关号保持；真实 live board 与发布 snapshot 一致。按独立 `openingPrefilledOtters` 构造干净盘（Empty=0、Cat=1），确认无玩家叉号/错误标记等残留，不能只看操作标记变 false，也不能假设所有格必须为0。
- C Legacy：原非 SP 实际高 rank，目标尺寸原值减1、实际 rank3/N；实际 rank 采用 `MaxRank>0?MaxRank:Rank`，兼容旧题；永久策略不变。
- C Linear：同资源 variant、同正 slot、新 L0 题；保留 `ReturningEvaluation` 原身份/评价；永久线与待决策略不变。通关 owner 提交、后续奖励与 Firebase 仍需另验。
- 恢复：匹配 generation/原题/目标/clean projection，进关和 attempt 等不重复；库存不增加；正常有效游玩时长允许递增但不得倒退。跨日期 V5 状态需单独核实，不能简单把日期变化当重放错误。

现阶段本地测试使用纯数据与模拟 ADB，只能验证脚本保护和误判拦截，不能证明现有 Android 包跑通核心业务。没有对应 Debug-Dev 包、完整备份或真实 hook 回执时，核心用例仍是待验收。
