# 第六至第八轮优化验收记录

2026-12-17 · 本地开发版 · [使用指南](../references/evaluation-workflow.md) · [第四、五轮记录](generation-quality-20261217.md)

## 交付概览

- 第六轮为 `studio.py check` 增加可选的增量检查。默认仍全量执行，临近交付和首次打开外部项目时建议使用默认模式。
- 第七轮从实际追踪的原片和正式审片中生成失败索引，并提供独立的匿名对照页。偏好投票不会写入正式验收账本。
- 第八轮按版本和调用入口选择四份模型档案。预检可指定失败症状，回看可关联该次审片的实际结论。写作建议不会覆盖原稿。

## 公开项目和选型

核对 GitHub 固定源码与仓库许可。下表日期为所查提交日期，仅反映该次快照的时间。采用本地兼容实现，没有引入模型权重、在线评测服务、数据库或运行时依赖。

| 项目 | 参考内容与维护信息 | 实际取舍 |
|---|---|---|
| [Turborepo](https://github.com/vercel/turborepo/blob/e43eabcd7920dfd268a9e06245e4031836cbc820/apps/docs/content/docs/crafting-your-repository/caching.mdx) · [MIT](https://github.com/vercel/turborepo/blob/e43eabcd7920dfd268a9e06245e4031836cbc820/LICENSE) | 2026-12-17，按输入、先决条件及输出复用确定性任务 | 按文件、引用集合、检查器和执行参数计算摘要。本地缓存只存摘要与整数，无需 Node 任务编排服务 |
| [FastChat 匿名对照](https://github.com/lm-sys/FastChat/blob/587d5cfa1609a43d192cedb8441cac3c17db105d/fastchat/serve/gradio_block_arena_anony.py)、[双向评判](https://github.com/lm-sys/FastChat/blob/587d5cfa1609a43d192cedb8441cac3c17db105d/fastchat/llm_judge/common.py) · [Apache-2.0](https://github.com/lm-sys/FastChat/blob/587d5cfa1609a43d192cedb8441cac3c17db105d/LICENSE) | 2025-06-02，参考匿名呈现、相对偏好和位置偏差处理。该快照较早 | 沿用两版对照思路。视频评审使用离线网页、随机换位和项目内平衡，免部署对话模型或裁判服务 |
| [Wan2.1 入口](https://github.com/Wan-Video/Wan2.1/blob/9737cba9c1c3c4d04b33fcad41c111989865d315/generate.py)、[任务尺寸表](https://github.com/Wan-Video/Wan2.1/blob/9737cba9c1c3c4d04b33fcad41c111989865d315/wan/configs/__init__.py) · [Apache-2.0](https://github.com/Wan-Video/Wan2.1/blob/9737cba9c1c3c4d04b33fcad41c111989865d315/LICENSE.txt) | 2026-03-05，文生、单图和首尾帧有不同输入 | 只在明确匹配上游实现时严格核对支持尺寸与引用路径。帮助文案中的帧数建议单列提示，不外推至其他模型版本 |
| [LTX-Video 入口](https://github.com/Lightricks/LTX-Video/blob/50f0aef1297574a4b29acbdb874e3a363a6d5f2e/ltx_video/inference.py#L416-L483)、[配置](https://github.com/Lightricks/LTX-Video/blob/50f0aef1297574a4b29acbdb874e3a363a6d5f2e/configs/ltxv-13b-0.9.8-distilled.yaml)、[写作指南](https://github.com/Lightricks/LTX-Video/blob/50f0aef1297574a4b29acbdb874e3a363a6d5f2e/README.md#L282-L301) · [Apache-2.0](https://github.com/Lightricks/LTX-Video/blob/50f0aef1297574a4b29acbdb874e3a363a6d5f2e/LICENSE) | 2026-11-02，条件帧和强度校验、补齐、短提示词增强 | 限定到旧版 0.9.8 档案。检查条件媒体和参数对应关系。自动填充可裁回，给提示而不阻断。其他 LTX 系列不套用该规则 |

Seedance 2.0 和 2.5 使用[已有项目记录](../references/jimeng-seedance-2.5.md)及原工作室约定，仅作经验提示。未验证在线入口的实时变化。补充查询 Gitee 时主要得到通用文档，未找到可同时核实授权与本项目接口匹配度的更优候选。

## 第六轮实测

在本机 Windows 上复制 `examples/demo-v3` 成临时多集作品。每个规模预热一次，随后四路并发、9 轮计时，单位毫秒。每轮使用新目录，冷缓存指该目录第一次建立检查缓存。全量和增量轮换顺序，单镜改稿位置从第一集轮换到末集。计时含进程启动、读写与序列化。移除增量专有的 `cache` 数值后，逐项比较完整回执和顺序。

| 集数 | 检查项 | 全量 | 初次增量 | 无改动复查 | 复查耗时降幅 | 改后全量 | 改后增量 | 单改命中 |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 8 | 17 | 129.01 | 158.11 | 83.41 | 35.3% | 126.26 | 125.13 | 16/17 |
| 24 | 49 | 138.50 | 190.91 | 94.00 | 32.1% | 135.54 | 133.25 | 48/49 |
| 64 | 129 | 199.31 | 314.50 | 124.75 | 37.4% | 197.63 | 152.44 | 128/129 |

8 集和 24 集改动一镜时差异分别约 0.9% 和 1.7%，不足以判断稳定提速。64 集改稿后耗时下降约 22.9%。首次建库需要前后核对输入，三种规模都较慢。实际作品若含大量动态检查或复杂提示词告警，收益会变化。

首版实现对单镜改稿还会启动完整素材引用检查。复核后改为只在原结果零诊断且引用名和素材清单未变时复用。全量和增量均保留独立的生成追踪，不能凭素材名称替代文件内容校验。冷启动并发预读文稿，命中后避免启动无用子进程。

```bash
python tests/benchmark_checks.py --incremental --episodes 8 --runs 9 --jobs 4
python tests/benchmark_checks.py --incremental --episodes 24 --runs 9 --jobs 4
python tests/benchmark_checks.py --incremental --episodes 64 --runs 9 --jobs 4
```

## 第七轮实测

- 在识别为 RTX 5070 Ti 的本机上，通过 FFmpeg 的 `h264_nvenc` 编码两段临时测试图案。Chrome 实测 1280×900 和 390×844，检查双视频解码、联动播放、暂停、重播、快速切换、四种选择和模拟票据。网页不加载远程资源。
- 初版两路启动有约 115 毫秒偏差。现在等待两路就绪，联动期间超过 60 毫秒时校正，设置冷却间隔。一次复测暂停读数分别为 0.6257 秒、0.6256 秒。该读数仅代表这次浏览器测试，不承诺任意片源都能逐帧同步。
- 单独测试重复投票、页面损坏、旧版模板复核、原件被换、同内容重复、审片版本错绑、未审、暂定、失效旧片、整集隔离、跨组复用正文及不同版本分层。
- 当前工作区仍没有可据以计算真实模型优劣的审片台账。临时视频和模拟投票只用于测试流程。正式数据不足时校准命令退出 1，不报告虚假的精确率或胜率。

## 第八轮实测

三份可直接预检的示例为 [Seedance 多素材](../examples/prompt-craft/seedance25.example.json)、[Wan 文生](../examples/prompt-craft/wan21.example.json) 和 [LTX 单段动作](../examples/prompt-craft/ltx098.example.json)。LTX 示例特意保留短稿，以观察增强提醒。

13 种成片症状均有修订动作和复查方法。回看明确拒绝的特定尝试时只读取同一次审片结果。通过的新版不会继承历史失败建议。测试还覆盖未知版本、相似名称、不同入口、任务和尺寸冲突、条件帧越界、参考顺序、可选权重与正文隐私。没有调用真实视频生成模型，未证明任一改词方式提高了真实成片质量。

## 回归记录

- 42 个自检脚本均退出 0，原版媒体自检使用获准的临时合成片。未配置实景接缝样片，相关抽帧跳过。
- 180 项单元测试通过，较前一轮增加 37 项。88 条触发评测、20 项无参退出码、21 项 JSON 契约、技能索引与 40 份离线提示词样本均通过。
- demo 项目 3/3、C11 迁移往返、两镜输入追踪复验与 `git diff --check` 均通过。新脚本和专项测试的 Ruff 检查通过。与 HEAD 相比，改动的既有脚本及测试仍有 63 条历史提示，按文件和规则计数没有新增。
- 以上为本机验证，未执行远端 CI、付费任务、技能同步、Git 提交或发布。
