# 提交后真机自动验收

这是每个任务可单独选择的流程：实施与检查 → Commit → 你打包并安装 → 工具连接手机逐条操作、截图并判断 → 复核异常。原有“提交前人工验收”仍是默认方式。

控制台支持选择已连接的真实手机，以及通过 ADB 连接的 Android 模拟器（包括 BlueStacks），自动识别平台、项目应用标识及已安装的版本，然后开始逐条测试。模拟器结果单独记录，不替代 Android 真机验收。原有手填方式保留为旧服务兼容入口。Commit、打包成功和自动用例结果分别记录，不能互相替代。

手机操作方式默认仍为 Appium。在验收页的“高级设置 → 手机操作方式”可单独选择 Mobile MCP；该方式保留 LogViewer 日志采集，切换后需要重新识别应用。安装 Mobile MCP 不会改变已有任务的默认流程，也不会自动启动手机测试。

2026-10-28 已在一台 iPhone 16e 上用 FIR 1.17.0（27）完成「回流残局清档实验英文按钮显示」单条检查，Appium 执行点击、LogViewer 保存日志，当前聊天 Agent 判断实际截图；这不代表后台模型入口、其余业务用例或 Android 已完成真机验收。该次独立记录没有写入任务验收状态。

## 本机准备

以下是首次部署或迁移机器时的准备步骤，已有环境不必重复安装。更新代码后需等后台任务结束，再正常重启控制台 Worker 并刷新页面；旧服务未声明设备发现能力时，前端继续显示手填入口及更新提示。设备服务的驱动、签名和调试授权只需在本机准备，正常每次验收直接复用。

先按 [Appium 安装文档](https://appium.io/docs/en/latest/quickstart/install/) 准备兼容的 Node.js / npm。Android 还需要 Java、Android SDK 和 Platform Tools；iOS 需要 macOS、完整 Xcode，以及与当前 iOS / Xcode 匹配的 XCUITest 驱动。版本对应关系请查看 [XCUITest 系统要求](https://appium.github.io/appium-xcuitest-driver/latest/getting-started/system-requirements/)，不要仅凭“最新版本”推断所有旧手机都兼容。

```sh
npm install -g appium
appium driver install uiautomator2
appium driver install xcuitest
appium driver list --installed
appium driver doctor uiautomator2
appium driver doctor xcuitest
```

驱动安装和 Doctor 使用 [Appium 扩展命令](https://appium.io/docs/en/latest/reference/cli/extensions/)。先解决必需依赖，再建立设备会话。已有 Appium 环境时先核对当前版本和已装驱动，不必重复安装。

Android 手机需要开启开发者选项和 USB 调试，连接后在手机确认当前电脑。运行 `adb devices -l`，复制状态为 `device` 的目标序列号；不要使用显示为 `unauthorized` 或 `offline` 的设备。提前安装当前版本的 APK，并准备测试用例要求的账号、存档和入口。首次创建 UiAutomator2 会话可能安装它的测试辅助组件；这不等于重新安装或清空被测 App。

iPhone 需要信任当前 Mac、开启开发者模式，并在 Xcode 的 Devices and Simulators 中可见。使用 `xcrun devicectl list devices` 核对 UDID。提前安装有效签名的目标 IPA；Ad Hoc 签名必须包含该设备。按 [XCUITest 设备准备文档](https://appium.github.io/appium-xcuitest-driver/latest/getting-started/device-setup/) 完成手机设置。

## 启动 Appium

普通本机服务：

```sh
appium --address 127.0.0.1 --port 4723
```

控制台中填 `http://127.0.0.1:4723`。执行器也接受显式端口的 `http://[::1]:PORT`，以及服务器确实以 `/wd/hub` 启动时的该固定前缀；不接受远程主机、URL 凭据、其他路径或重定向。无需开启 `--relaxed-security`、任意 shell 或 CORS。启动参数说明见 [Appium Server 文档](https://appium.io/docs/en/latest/reference/cli/server/)。

### iOS WebDriverAgent 签名

iOS 自动操作依赖 WebDriverAgent（WDA），不是仅插上手机即可使用。执行器固定发送设备 UDID、App Bundle ID 和 XCUITest 能力；签名或已运行 WDA 的连接由本机 Appium 配置提供。

一种方式是在 Appium 启动时设置默认签名能力。以下 Team ID 和 Bundle ID 是占位符，需要替换为你自己的有效签名配置：

```sh
appium --address 127.0.0.1 --port 4723 \
  --default-capabilities '{"appium:xcodeOrgId":"YOURTEAMID","appium:xcodeSigningId":"Apple Development","appium:updatedWDABundleId":"com.yourteam.WebDriverAgentRunner"}'
```

该 Bundle ID 要有匹配的 provisioning profile。先依官方指南在这台 Mac 上完成一次 WDA 真机签名、构建和启动，再从控制台运行用例；初次构建可能超过执行器单次请求的等待上限。另一种方式是你已自行启动并转发好 WDA，此时可改用：

```sh
appium --address 127.0.0.1 --port 4723 \
  --default-capabilities '{"appium:webDriverAgentUrl":"http://127.0.0.1:8100"}'
```

第二种命令不会替你启动 WDA。签名能力和 `webDriverAgentUrl` 的正式语义见 [XCUITest Capabilities](https://appium.github.io/appium-xcuitest-driver/latest/reference/capabilities/)。本工具不读取证书私钥，不替你登记设备，不配置签名。不要在服务器默认能力里附加被测安装包、重置或自动卸载设置；本流程使用已安装的包与原有数据。

## 可选 Mobile MCP 操作方式

当前适配器固定使用 `@mobilenext/mobile-mcp@1.0.14` 与 `go-ios@1.3.2`，安装在本项目 `.runtime/mobile-mcp`。从仓库根目录执行：

```sh
bash scripts/setup-mobile-mcp.sh
```

该脚本使用固定版本安装并禁用 npm 安装脚本，创建项目内的 `bin/ios` 包装命令及 `start-ios-tunnel.command`，检查 go-ios 版本；不写入全局 MCP 配置，也不连接或操作手机。Node.js 需要满足上游包要求。安装完成后，在控制台 Worker 空闲时加载新代码并刷新页面，服务声明 `deviceAcceptanceMobileMcp` 能力后才会提供该选项。上游功能与真机准备见 [Mobile MCP](https://github.com/mobile-next/mobile-mcp) 和 [iOS 真机说明](https://github.com/mobile-next/mobile-mcp/wiki/Getting-Started-with-iOS-Real-Device)。

### iPhone：复用已签名 WDA

iOS 当前采用 Mobile MCP 的 legacy 连接方式，复用手机上已签名并运行的 WDA。必须保持 `127.0.0.1:8100` 转发到所选 iPhone 的 WDA；适配器会独立核对转发后的设备身份，身份不符会拒绝发送点击。WDA 的签名、手机信任和开发者模式仍然需要准备。

用户态 tunnel 使用项目内的配对记录。把下例 UDID 替换为测试手机的实际硬件标识，并保持终端运行：

```sh
.runtime/mobile-mcp/start-ios-tunnel.command YOUR_IPHONE_UDID
```

这个兼容连接必须使用 tunnel 信息端口 `60105`。安装脚本生成的 `bin/ios` 包装命令固定传入 `--tunnel-info-port=60105`；go-ios 新版本的默认 `28100` 与此处 legacy 检查不一致，不能直接用默认端口启动后就认为 MCP 已就绪。tunnel、WDA 和 `8100` 转发分别是连接条件，缺少其中任一项都需要先恢复连接。安装脚本不会代替 WDA 签名或启动。

### Android：真实设备与可选模拟器

Android 使用固定 Mobile MCP 包默认的 mobilecli 路径，仍要求本机 Android Platform Tools；真机需要 USB 调试及手机授权，模拟器需要实例已启动并连接 ADB。控制台与适配器核对所选设备 ID、平台、类型和在线状态；找不到指定设备时直接报告阻塞，不自动换成其他设备。Android 真机与模拟器的实际兼容性需分别验证。

### 控制台接入与耗时

选择 Mobile MCP 时 `automationBackend=mobile_mcp`，未提供该字段仍按 `appium` 执行。MCP 模式必须使用 LogViewer；设备准备、启动和排队执行前都重新核对所选后端及安装版本。切换操作方式会清除旧准备结果，保留已选手机、用例范围和历史运行记录。服务只启动本轮私有的 MCP 进程，并通过受限动作接口调用工具；模型不会直接获得安装、卸载或任意 MCP 工具执行权限。

当前 AI 判断仍基于截图，每一步独立调用模型。使用 MCP 并不自动让 Unity 游戏控件变成可访问性元素，也不自动减少模型判断次数，因此不能仅凭换操作方式承诺提速。`run-result.json` 的 `timings` 按毫秒记录连接、激活、截图、动作、判断等阶段，以及整轮 `total_ms`；逐用例也保留阶段累计耗时。比较时应使用同一手机、同一安装包、同一用例、同一判断方式和相同起始状态，区分连接准备与实际操作耗时。LogViewer 的整轮准备时间在执行器外，需要单独计入完整启动耗时。

本节说明接入方式与验证方法，不表示 Mobile MCP、Android 或后台 AI 已完成真机验收。实际结果以对应运行证据和人工复核为准。

## 从 Commit 到逐条测试

1. 新建任务时选择“提交后真机自动验收（可选）”；未提交且空闲的任务也可切换。目标平台默认 Android + iOS，也可在提交前选择单平台；提交后锁定该范围。完成实施、Review 或快速检查后核对 Diff，再 Commit。
2. 按团队现有流程打包，例如使用 Jenkins，并把测试包安装到手机。控制台不会自动 Push、触发 Jenkins 或发布安装包。包来源链接改为可选备注，可填 FIR 分发页，无需 Jenkins 链接。
3. 连接手机并回到真机验收页，选择手机。平台随设备识别；应用标识从当前任务的 Unity 项目配置按平台读取，版本从手机上实际安装的应用读取。高级设置可选择操作方式，并覆盖应用标识、Appium 或日志地址；默认操作方式仍为 Appium。无需手填设备 ID、版本，也不需要再勾选安装确认。
4. 启动当前平台验收。工具创建保留数据的会话，启动或激活指定 App，再截图；之后按用例调用模型决定受限动作，并由宿主执行。可观察当前用例、动作记录、截图、日志和状态。
5. Android 和 iOS 分别执行；每次只跑选中的一个平台。所有选定平台按当前提交和当前用例记录验收结果，旧提交或旧用例的通过记录只作历史参考。
6. 复核失败、阻塞或无法判断的条目。真实缺陷可连同证据进入 Bug 修复；修复后重新 Commit、打包、安装和复测。不要把尚未执行或环境不通直接标成通过。

### 可选的用例整理与前置条件检查

已有人工用例可以按任务显式整理成稳定测试项。整理会保存原始用例、来源索引和历史运行，合并同义重复项，并把每条标为“可自动执行”“缺前置条件”或“外部验收”；不会删除原必测要求或把缺条件项改为通过。没有启用此整理的任务仍保留原来的整套用例入口，提交前人工验收、默认 Appium 和原日志选择均不变。

启用后，验收页会显示整理前后数量、每项合并来源、明确核对的目标文字，以及仍需准备的存档、受控时钟、故障注入或后台证据。运行范围默认选择“可自动执行用例”；也可在其中进一步选取。缺条件和外部验收项不能直接勾选启动，不再将它们逐条交给手机执行器后重复报阻塞。选定 LogViewer 的任务继续使用本轮独立采集。

这类运行始终保留为部分验收：即使可自动执行项全部通过，缺条件与外部验收要求仍未完成。旧用例版本的结果单独标为历史记录，不沿用为新版本通过；当用例再次变化，原整理结果会过期，必须重新核对。服务须声明 `deviceAcceptanceCasePlan=true` 和部分用例能力，否则页面拒绝启动，不回退成整套执行。

模型连接中断、判断超时和返回格式异常分别显示，保留具体原因及有界恢复记录。恢复时重新观察当前画面，不重复已执行的手机动作；模型恢复本身不是测试证据。未定位指定目标时显示“测试目标尚未确认”，不能把另一项实验的界面异常当成当前功能失败。

### 设备选择与安装版本

设备列表明确区分“真机”和“模拟器”，不会把历史配对的离线设备当作已连接。Android 未授权时提示在手机上允许 USB 调试；iPhone 未连接、未信任或调试不可用时显示对应原因。没有安装项目应用或设备服务不可达时，准备检查会说明缺失项，无法开始。iOS 仍仅提供真机，不加入 Xcode 模拟器。

选择手机后的准备检查仅查询设备和应用信息，不创建测试会话、不重启游戏。真正点击开始时会重新读取手机；队列开始执行前再核对一次，期间断开或换包将停止本轮并说明原因。设备、版本和 Appium 地址等过期的前端预览不会被当作真实设备事实。

记录中 `buildIdentitySource=device_observed` 表示版本来自设备，`packageCommitVerified=false` 表示没有自动证明包由哪个 Git 提交构建。当前任务 Commit 仍用于关联运行和隔离历史结果，不能把相同版本号等同于已验证构建提交。旧手填入口继续保留其人工确认记录。

非 Unity 项目或需要固定默认值时，可在本机项目 Profile 中配置：

```json
{
  "deviceAcceptance": {
    "appIds": {"ios": "com.example.ios", "android": "com.example.android"},
    "appiumUrl": "http://127.0.0.1:4723"
  }
}
```

`GET /api/tasks/{id}/device-acceptance/devices` 列举设备；`POST /api/tasks/{id}/device-acceptance/prepare` 只读准备；原 start 接口传 `selectionMode=connected` 启用自动读取。这些接口仍受本机控制令牌、任务平台范围和原有提交/实施门禁保护。

### 在同一选择框中使用 BlueStacks

1. 启动 BlueStacks 实例并开启它提供的 ADB 连接，将当前 Android 测试包安装到该实例。先确认该实例出现在 `adb devices -l` 中，且状态为 `device`；需要连接时使用 BlueStacks 当前实例提供的本机 ADB 地址，不套用其他实例的端口。
2. 在验收页点击“刷新设备”，在原有“测试设备”下拉框中选择类似 `BlueStacks · Android 13 · 模拟器` 的项目。平台与安装版本仍自动识别，真机条目明确标为“真机”。
3. 操作方式保持原选择，默认仍是 Appium；需要时可在高级设置改为 Mobile MCP，并保留 LogViewer。选择或切换设备类型后，旧的准备结果失效，需要重新识别应用。
4. 点击“开始 Android 模拟器测试”。页面和历史记录都会标明模拟器来源；异常可以复核或带入 Bug 修复，但模拟器通过不会替代 Android 真机的必测结果。

只有服务声明 `deviceAcceptanceEmulators=true` 时才能启动模拟器测试。设备、准备结果、安装信息及运行记录包含 `deviceKind=real|emulator`，旧记录缺省按 `real` 兼容；前后识别类型不符会拒绝开始。同一提交和用例范围内，真机与模拟器分别保留最新轮次，较新的模拟器记录不会覆盖真机记录或关闭真机异常的复核入口。模拟器检查同样保留当前任务的提交和用例边界。

### 提交后又合入了代码

开始验收先比较任务关联提交与工作目录 HEAD；不同会直接显示两个提交号，不再用过期维护检查掩盖版本变化。点击验收页的“核实并关联当前提交”，服务核对现有 HEAD、任务文件归属和已提交内容，重新运行固定维护检查后更新关联。这个操作不执行 Git 提交，不启动手机测试，也不会将旧版本的验收记作当前版本通过。

只有当前 HEAD 包含原任务提交、原任务文件没有未提交或混合改动，且实际检查未发现本任务阻塞，才会关联。无关历史日志问题保留为维护提示，原 failed、Review、文件归属和历史验收记录不改写。代码失败、任务日志错误、版本或任务状态在检查中变化仍会拒绝；运行验收依旧按原用例完成。

如果已在控制台外提交或合并代码，Commit 页可能仍保留旧版本的检查证据。先刷新 Git 状态，再点击“重新核实当前版本”：控制台只读取当前已提交的任务文件并复跑支持的维护检查，保留原失败记录、原文件归属和运行待验项。只有当前证据证明是无关历史日志问题时，才转为单独维护提示；真实代码失败、任务自身日志错误和未提交的任务改动仍会阻断。核对具体结果后，可确认已有人工 Commit。此操作不执行 Git 提交，也不代替编译或真机测试。

## 判定和证据

可执行动作只有点击、滑动、向已聚焦输入框输入文本、Android 返回、启动指定 App、短暂等待和结束用例。iOS 没有本工具可调用的通用原生返回动作；模型必须点击 App 中实际可见的返回按钮。坐标使用设备 viewport 点，不直接套用截图像素。

每条用例保存初始画面和动作后画面、动作记录、当轮日志及模型结论。每次模型判断都必须描述当前截图中实际看到的事实；这些事实连同截图索引保留到下一步，不能把尚未观察的截图写成通过依据。通过需要明确的测试步骤和预期、模型确认前置条件成立，并为每一步引用已执行动作及其后截图。停在登录页、功能入口不可达或缺少指定存档属于条件未满足；模型应报告阻塞或待复核。

如果用例要求日志，模型必须针对每条预期引用本用例实际采集的完整日志行，引用至少 16 个字符。旧用例已读取的日志在新用例开始前排除，缺失日志、采集失败、过短或不存在的引用不能自动通过。默认 Appium 日志接口不可用时，纯 UI 用例仍可依据截图判断；显式选择 LogViewer 后，采集断线、停止、身份变化或丢行会将自动通过降为待复核。自然语言预期与截图 / 日志之间的语义仍由模型判断；索引和引用检查能阻止伪造来源，不能证明模型从未误判。

`passed` 是本轮自动判断；`failed` 表示观察到失败；`blocked` 表示环境、动作或条件阻塞；`needs_review` 表示证据不足或超过动作上限。会话关闭失败、取消和中断必须先处理并重跑，不能直接作为完整验收结果。Appium 方式只删除自己创建的会话，MCP 方式只停止本轮创建的 MCP 进程和临时身份校验转发；不清空存档、不卸载 App。清理失败时保留错误，不宣称已清理。

默认每条用例最多 30 次动作，单个 HTTP 请求最多等待 45 秒，单张截图上限 8 MiB。每次运行使用独立的本地证据目录，保留 `run-result.json`、逐用例 PNG 和 `device.log`。模型判断由宿主发起，截图与日志可能进入当前选用模型的输入；按现有账号和测试数据使用边界准备测试设备。

## 首次真机验证

先用不涉及购买、删档或账号变更的短用例验证双端能力，再运行整套回归：

| 操作 | 应看到 | 失败时如何判断 |
| --- | --- | --- |
| 选择明确 UDID 和已安装包，开始一条 UI 用例 | 首张截图来自指定 App，动作前后截图可打开 | 无会话：检查驱动 / USB / WDA；错误 App：核对 ID，不继续验收 |
| 点击一个可恢复的入口，再返回 | 每次动作有记录；坐标与真实画面一致 | 偏移：核对截图像素与 viewport 比例；iOS 用可见返回按钮 |
| 触发已知日志用例 | 结果中有真实完整日志引用 | 日志不可用或缺失：保持待复核，检查 Appium 驱动日志能力 |
| 故意填写无法满足的预期 | 返回失败或待复核，不显示通过 | 若误判通过，保留截图和模型输出，先修判定提示再扩大范围 |
| 运行中取消 | 后续不再发送操作，自己的会话被清理或明确显示清理失败 | 不要直接重叠启动另一轮；先查设备与 Appium 状态 |

以上是真机验收步骤，不是已执行结论。当前自动测试覆盖协议和门禁反例，不能替代此表的两端实测。

## 可选 LogViewer 日志证据

本机 DeviceLogViewer 需要包含 `ownedCaptureApi: 1` 接口；旧版本只提供浏览器 SSE，不具备自动验收所需的采集归属与丢失检测。为避免中断现有手动采集，可以另外启动同一源码的独立实例，例如：

```sh
python3 /Users/mac/Leanna/Tools/DeviceLogViewer/server.py \
  --host 127.0.0.1 --port 8775 --no-open \
  --profile /Users/mac/Leanna/Tools/DeviceLogViewer/profiles/pawdoku.json
```

在真机验收页面选择 LogViewer 并填 `http://127.0.0.1:8775`。这里只接受明确端口的 loopback HTTP，不接受远程地址、凭据、路径或重定向。手机控制和用于判断的截图由所选的 Appium 或 Mobile MCP 提供；Mobile MCP 模式固定保留 LogViewer，不能退回 Appium 日志。

宿主先创建 `LogViewerSource(url, platform, device_id, app_id)` 并调用 `prepare()`，再传给 `run_suite(..., log_source=source)`，最后在自己的 `finally` 中 `close()`。iOS 的 `device_id` 是硬件 UDID；适配器通过设备清单映射到 LogViewer 使用的 CoreDevice serial。

**iOS 控制台采集会在整轮准备阶段启动或重启目标 App 一次。** 时间、设备、App 和采集 ID 会记录在 `run.logCapture` 和执行器结果中；前置状态应在这之后准备。每条用例仅建立日志游标边界，采集中断后不自动重启 App 补证据。已有手动采集或其他 owner 占用时，新采集拒绝启动；结束只提交自己的 capture ID，不调用全局停止。

每条用例保存 `device.log` 原始文本和 `device-events.log`（JSON 结构的采集身份、边界、序号、接收时间、完整性和事件）。有界缓冲区覆盖了尚未读出的日志、事件被截断、游标断裂、服务断线、设备/App/采集 epoch 改变，均保留错误并要求复核。

边界明确标为 `host_receipt`：它能排除先前已到达的日志和其他采集，不能证明应用延迟输出的事件必然发生于当前用例。跨用例的业务断言仍需要 App 自身的动作/attempt/关卡身份关联；不能仅凭接收时间把旧事件当成新动作结果。第一轮宜选无购买、删档和长时间条件的单条 UI 用例；选择部分用例不会把整个平台或整项任务标记为已验收。
