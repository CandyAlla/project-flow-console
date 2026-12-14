# 统一交付版本的离线恢复演练

切换前先复原一份可核对的旧版副本。升级期间可使用同一份基准比对变更，保留新产生的审批、失败与外部回执。工具只读指定来源，恢复只写入全新的隔离目录。它不会停止服务、执行迁移、改写原目录、重放任务或启动任何应用。

## 1　冻结现场

- 暂停新派发。确认所有在途写入已结束，或已查清最后一次写入的实际结果。分别核对 Git、出包、安装、设备和对外操作。超时后结果未知的动作单列，禁止自动再做一次。
- 正常停止使用本批数据的 Hub、各项目 Worker 及其他写入进程。命令中的 `--stopped` 表示操作者已完成核实，工具无法判断其他主机或进程是否仍在写入。
- 明确指定运行数据根目录和项目配置目录。运行数据应覆盖项目任务、人员管理库、跨任务关联、验收记录、发布及效果回执。使用旧版应用的独立发行副本作为 `--application`，保留版本及来源。该选项省略时不会备份应用。
- 清点外置配置、独立证据库、工具依赖及 Git 工作树，按各自既有方法留存。工具不跟随绝对路径引用，不读取外部凭据服务。快照可能包含用户资料、文档、设备截图及本机密钥，保存在受保护的本地位置，不放入 Git、共享盘或对外附件。

## 2　保存并复核

在工作台仓库中执行。以下路径是示例，`/offline` 的对应父目录需已存在。应用、配置、运行数据及快照目录相互独立。每次使用新的快照和恢复目标名。

```sh
python3 -B scripts/delivery_snapshot.py backup --stopped \
  --runtime /offline/source/runtime --config /offline/source/profiles \
  --application /offline/source/previous-app --output /offline/before-upgrade
```

把输出的 `sha256` 单独保存在受控的切换记录中。将下列 `EXPECTED_SHA256` 替换成该值。

```sh
python3 -B scripts/delivery_snapshot.py verify \
  --snapshot /offline/before-upgrade --expected EXPECTED_SHA256
python3 -B scripts/delivery_snapshot.py restore \
  --snapshot /offline/before-upgrade --expected EXPECTED_SHA256 \
  --output /offline/rehearsal
python3 -B scripts/delivery_snapshot.py compare --stopped \
  --snapshot /offline/before-upgrade --expected EXPECTED_SHA256 \
  --runtime /offline/rehearsal/runtime --config /offline/rehearsal/config \
  --application /offline/rehearsal/application
```

首次比对应得到 `identical=true`。工具两次核对来源内容，检查文件路径、字节数、权限、SHA-256、SQLite 完整性和目录集合。任务按相对路径区分，清单保留审批与执行字段的摘要、任务状态计数及关键表行数。状态计数用于定位复查范围，同一任务可以同时包含执行记录和失败记录。清单同目录的校验文件能发现意外损坏，独立保存的摘要用于核对清单自身是否遭到替换。

遇到符号链接、特殊文件、非空 WAL 或事务日志、文件缺失或校验失败时应暂停。请核对数据库所有使用方是否已正常关闭，保留原始日志。不要删除事务文件、替换摘要或把不完整输出当作备份。目标已存在时命令拒绝覆盖。发现 `INCOMPLETE` 时保留该目录排查，恢复时另选新位置。

## 3　用隔离副本演练

在隔离环境核对路径和配置。历史绝对路径可能仍指向原工作树或设备。禁用实际网络出口、调度、后台模型、真机和外部写入，保留原配置副本，再执行预定的离线升级。按原样再执行一次，确认迁移没有重复创建任务、关系或权限。

重复上面的 `compare` 命令，检查 `added`、`missing`、`changed`、`taskChanges`、目录变化和数据库各表计数。命令返回 0 表示核对一致，1 表示有变化待审，2 表示操作或校验失败。数据库文件变化需要核对具体业务记录，即使行数未变也可能有内容被替换。

| 演练对象 | 必须保留的事实 |
|---|---|
| 处理中任务 | 原任务 ID、运行阶段、已执行动作与未知结果。没有第二个写入者 |
| 待批准任务 | 审批范围、预约和待批准状态。未授予的新提交权限仍为空 |
| 有失败的任务 | 平台、用例、原失败、截图与待补项。其他平台通过不会消除失败 |
| 已批准任务 | 原批准、提交、对应规则和材料依据。无重复审批或重复提交 |
| 版本清单和侧表 | 需求及直接绑定、共同交付历史、决策、撤销记录、实装与发布证据 |

本仓库可使用 `python3 -B -m unittest discover -s tests -p 'test_delivery_snapshot.py'` 运行合成演练。它在临时目录覆盖上述状态、重复初始化、变更识别和损坏拒绝。生产恢复仍需核实实际版本、目录、依赖和原操作回执。

## 4　切换与回退

应用、接口和页面一同切换。刷新旧页面，复核唯一写入者以及原项目、分支、权限和证据后，才按原授权恢复调度。有漏项、权限异常、重复派发或不可恢复的记录时保持暂停。

需要回退时再次冻结并另存升级后现场。用旧快照恢复到另一个全新位置，与新现场逐项比对。先保留新增提交、审批、失败、设备及发布回执，旧版不能表示的事项另行保留且不得放行。确认恢复版本能安全读取核对后的数据，再由操作人切换应用和数据目录。不要用旧快照覆盖现有运行目录。
