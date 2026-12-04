# 剪映草稿交接

2026-10-31 当前为 **互动重点版 v8**：直接加工用户提供的 MP4，保留完整问句“AI 同时干几个任务，你还记得谁做到哪了吗？”、正文、结尾、17 句烧录字幕及原混音。总长 **33.9 秒**，本轮只保存草稿，未导出新版完整成片、未发布。

**五个动画片段已按顺序合入主轨，一条原混音从零点完整对齐，草稿已命名并保存。** 旧 17 条文本轨及女声 / BGM / SFX 三条独立音轨已移出当前时间线，避免重复字幕或声音。

- 实际草稿名：**DevConductor-EP01-为什么做这个工具-互动重点版**；主线程已操作 GUI，并读取 `root_meta_info.json` 核对完整名称。
- 本机位置：`/Users/mac/Movies/JianyingPro/User Data/Projects/com.lveditor.draft/10月31日`。
- 当前时间线：5 个主轨镜头、1 条原混音；30 fps，总时码 **00:00:33:27**。17 句字幕已烧录在视频像素中，不是独立文本轨。
- 原视频文件保持；动画仅突出原画面的问句、数字、流程步骤、任务选择、当前节点和关注提示，未增加业务状态。

| 镜头 | 时间轴范围 | 当前内部素材 | 帧数 |
| --- | --- | --- | ---: |
| 01 · 问句与数字 | 0–6.9 秒 | [shot-01-motion.mp4](video/motion-v8/shot-01-motion.mp4) | 207 |
| 02 · 四步流程 | 6.9–12.9 秒 | [shot-02-motion.mp4](video/motion-v8/shot-02-motion.mp4) | 180 |
| 03 · 任务切换 | 12.9–18.133333 秒 | [shot-03-motion.mp4](video/motion-v8/shot-03-motion.mp4) | 157 |
| 04 · 任务与当前节点 | 18.133333–29.533333 秒 | [shot-04-motion.mp4](video/motion-v8/shot-04-motion.mp4) | 342 |
| 05 · 关注收尾 | 29.533333–33.9 秒 | [shot-05-motion.mp4](video/motion-v8/shot-05-motion.mp4) | 131 |

五段实测均为 1080 × 1920、30 fps、仅视频流，合计 1017 帧。原底部字幕保持，不能再叠加导入参考 SRT。

## 原混音保留

唯一音轨为 [source-mix.m4a](audio/motion-v8/source-mix.m4a)，从零点开始，剪映面板 **0.0 dB、淡入 / 淡出均为 0.0 秒**。女声、音乐与音效保持原视频中的混音关系，本轮没有补音效或再次叠加 BGM。

[音频保留报告](audio/motion-v8/source-mix-report.json)记录：1462 个 AAC 包的内容、大小及 PTS / DTS / 包时长全部一致，解码 PCM 也逐样本一致。原 MP4 音轨时长元数据为 33.877914 秒，M4A 重算为 33.9 秒；两者解码均为 1494976 个采样帧（约 33.899683 秒），属于容器元数据差异，没有补音或增加音频包。这是文件证据，不是听感验收。

## 核对范围

已实测五段素材规格，并将问句、数字、流程、点击圈、疑问字卡、当前节点和关注提示的七个指定代表帧与原 MP4 对照：原文字、状态和底部字幕完整，未见明显裁切、脏边或重影。此检查不是全片逐帧验收。GUI 完成状态来自主线程实际操作与草稿索引读回；五张截图已读取并目视核对：[开头重点](jianying-evidence/motion-v8-hook.png)停在 01:05，[当前节点](jianying-evidence/motion-v8-node.png)停在 27:17，[命名与保存](jianying-evidence/motion-v8-saved.png)停在 26:24；[音频设置](jianying-evidence/motion-v8-audio.png)显示唯一音轨和 0 dB / 零淡入淡出，[完整结尾](jianying-evidence/motion-v8-ending.png)显示 33:27 与末句。主线程抽播放了开头约 0–6.9 秒及 24.1–33.9 秒，最终停在 26.8 秒节点处；不是全片连续视觉或听觉验收。

主观听觉、发音、手机发布预览及三秒完播率未验证；本轮没有新版完整 MP4 导出检查。保留素材原位置，避免剪映丢失引用。

## 历史版本

v7 **节点进度配乐版**曾使用五个无字幕片段、17 条独立字幕及女声 / BGM / SFX 三轨。它在 24.466667–29.533333 秒展示原版节点：任务“调整设置页间距”，Plan 验收与 Worktree 已完成、执行当前、人工验收后续，明确标记演示数据。音乐来源为剪映库《轻快的宣传音乐》—HD235，源文件已烘焙约 −21.974 dB 衰减、0.7 秒淡入、1.2 秒淡出；音效共七处。这些是上一轮制作记录，当前以用户 MP4 原混音为准，不再单独导入。历史 GUI 证据：[节点](jianying-evidence/progress-v7-nodes.png)、[继续推进](jianying-evidence/progress-v7-continue.png)、[首帧](jianying-evidence/progress-v7-first-frame.png)、[保存](jianying-evidence/progress-v7-saved.png)。详细数值留在[核验历史](verification.md)。

v6 的[保存截图](jianying-evidence/question-v6-saved.png)仅证明上一轮两音轨与旧第 4 镜头；v5 开头已被用户否定。[v4 有声成片](video/conversational-v4/episode-01-conversational-preview.mp4)与[更早逐句女声版](video/voice-v3/episode-01-female-voiced-preview.mp4)均只作历史参考。
