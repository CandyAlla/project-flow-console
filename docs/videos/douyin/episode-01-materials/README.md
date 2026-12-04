# 第一期 · 视频素材包

当前为 **互动重点版 v8：33.9 秒、五段画面、原视频 17 句烧录字幕**。直接基于用户提供的 MP4 加入局部放大、点击圈和节点强调，完整问句、正文、关注结尾及节奏保持；原视频文件未修改。

**五段动画素材与一条原混音已合入剪映，草稿已命名并保存。** 草稿名为 **DevConductor-EP01-为什么做这个工具-互动重点版**。本轮仅保存草稿，没有导出新版完整成片，也未发布。打开[素材索引](index.html)预览内部片段；实际时间线与证据见[剪映草稿记录](jianying-draft.md)。

## 当前资料

| 资料 | 用法 |
| --- | --- |
| [01 · 问句与数字](video/motion-v8/shot-01-motion.mp4) / [02 · 四步流程](video/motion-v8/shot-02-motion.mp4) / [03 · 任务切换](video/motion-v8/shot-03-motion.mp4) / [04 · 当前节点](video/motion-v8/shot-04-motion.mp4) / [05 · 关注收尾](video/motion-v8/shot-05-motion.mp4) | 五段内部导入素材，1080 × 1920、30 fps；合计 1017 帧、33.9 秒。均无音轨，已保留原视频烧录字幕。 |
| [原混音 M4A](audio/motion-v8/source-mix.m4a) / [音频保留报告](audio/motion-v8/source-mix-report.json) | 从用户 MP4 直接复制 AAC 音频包，女声、BGM、音效一起保留；作为唯一音轨从零点导入，0 dB、无新增淡入淡出。 |
| [字幕参考 SRT](subtitles-question-v6.srt) / [逐句时间线 CSV](edit-timeline.csv) | 保留原 17 句与时码，供对照。当前字幕已在画面中，不再叠加导入 SRT；旧文本轨与三条独立音轨已移出时间线。 |
| [9:16 封面](covers/cover-9x16.png) / [3:4 封面](covers/cover-3x4.png) / [发布文案](publish-copy.md) | 保留现有素材与文案草稿，本轮未重新设置封面或发布。 |

前三段仍为聊天示意，第四段为原版前端配演示数据，第五段为关注字卡。动画强调现有信息，没有创建新的任务状态；节点画面不是后台实际执行证据。来源见[产品说明](capture/PROVENANCE.md)与[节点捕获记录](capture/progress-v7/capture-log.json)。

## 源文件与历史

- 当前输入为[用户提供的 MP4](audio/4431D51E-B491-4F59-8C5D-15F08B96068D/4431D51E-B491-4F59-8C5D-15F08B96068D.mp4)；动画处理见[镜头 1/2/3/5 脚本](design/render-motion-v8.py)与[镜头 4 脚本](design/motion-v8-shot04.py)。它们仅生成内部片段，不导出完整成片。
- [核验记录](verification.md)包含实际解码帧数、指定代表帧目视对照及音频保留报告；未作全片逐帧或主观听觉验收。
- v7 的[节点素材](video/progress-v7/shot-04-progress.mp4)、[背景音乐](audio/progress-v7/cheerful-bgm.wav)、[七处音效](audio/progress-v7/progress-sfx.wav)及[保存截图](jianying-evidence/progress-v7-saved.png)保留为历史；当前不再单独叠加这些声音轨道。
- [统一时码](design/timing.js)与[原画面源文件](design/stage.html)保留为来源；[v4 有声成片](video/conversational-v4/episode-01-conversational-preview.mp4)和[旧总览](contact-sheet.html)不代表当前动画草稿。

听觉、发音和手机发布预览仍待完成；没有发布数据，未验证三秒完播率提升。本轮未修改产品运行逻辑。
