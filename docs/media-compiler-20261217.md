# 第十轮与第十一轮验收记录

2026-12-17。开发源基线 `bf95fc9`，保留前十轮工作和原有本地改动。第十轮完成单镜实片检查与证据回看，第十一轮完成模型稿编译和来源复核。两条路径均可独立使用。原有项目不会因更新而自动加载模型或提交任务。

## 第十轮实测

[实片检查指南](../references/media-qc.md)给出使用方法。以下是一次可复查的本机实测，数据不用于估算短剧生产收益。

- 设备为 NVIDIA GeForce RTX 5070 Ti，驱动 621.47，PyTorch 2.13.0+cu130，CUDA 13.0。视频经过 `ffmpeg.cuda`、`scale_cuda`、NV12 回读和 CUDA 批量计算。音频由 FFmpeg 读出分声道 PCM，主要信号统计在显卡上完成。没有切换到 CPU 推理。
- 使用 [MDN 视频元素示例](https://github.com/mdn/content/blob/main/files/en-us/web/html/reference/elements/video/index.md)的 [flower.mp4](https://developer.mozilla.org/shared-assets/videos/flower.mp4)。原片 SHA-256 为 `0cd83d944a6ca7822b4a8306cecc60a36e859b041f6702c6a1ad9ead78924451`。仅在被忽略的本地 `out/` 中保留验证副本。
- 使用 [CLIP-ViT-B/32 的本地文件](https://huggingface.co/sentence-transformers/clip-ViT-B-32/tree/327ab6726d33c0e22f920c83f2ff9e4bd38ca37f/0_CLIPModel)。`model.safetensors` 共 605157884 字节，SHA-256 为 `99d28a652e6ec46629ab7047a0ac82c69b1fe11e0ce672c43af65d3a9a3fc05d`，与模型仓库公布的 LFS 摘要一致。配置与分词文件也核对了 Git 对象指纹。模型和实测视频均不属于技能分发文件。

| 检查 | 观测到的结果 |
|---|---|
| 原片 | H.264 960×540，视频 5.005 秒，逐帧核对 150 帧。双声道音频 48000 Hz，5.055 秒，峰值 0。MS6 标出整轨近静音 |
| 抽样 | 第 1、22、43、65、86、108、129、150 帧。第一次联调发现按分桶中心取样会漏掉首帧，语义模块拒绝给分。已改成多点取样固定首尾，中间依实际帧 PTS 取样 |
| 图文 | 花朵相对办公键盘的余弦差均值 +0.14794。特意互换正反例后，均值 −0.14794，最低点在第 65 帧，2.135467 秒，差值 −0.15693，触发 MQ5 |
| 图像与时间 | 首帧对后续帧相似度最低 0.91156。以同一首帧的局部图作参照，首个采样点超过 0.999，最低 0.85542 出现在第 150 帧。该用例只验证参考图、裁剪和时间定位 |
| 回看页 | Chrome 打开本地 HTML，识别 960×540 原片，点击最低分定位到 2.135467 秒并显示有效取样区域。折叠项和清除框选通过，375 像素视口没有横向溢出 |
| 临时 NVENC 测试 | 已知 40 帧输入检出第 1–5 帧黑场、第 6 帧突变、第 16 帧单帧闪变、第 17–40 帧近冻结，并覆盖静音、近满幅、0.2 秒音画差及分批边界 |
| 与任务回执联调 | 用临时测试账本绑定公开样片，初次和复用增量检查均为 7/7，复用 4 项、实查 3 项。同镜新提交后有且只有旧报告核对失败，旧尝试仍可单独复核。未产生正式审片记录 |

限于固定区域与有限采样，相似度可能受人走出区域、遮挡、光线与正常切镜影响。未经实片审片校准，不能据此确认换脸、手部穿透、口型或种种短剧质量缺陷。音频信号也不代表台词和音画语义匹配。

## 第十一轮实测

[编译指南](../references/generation-quality.md#从镜头意图编译模型稿)与[可运行的镜头意图和目标](../examples/prompt-compiler)展示同一组事实如何按模型组织。每次编译都保留来源区间与规范 JSON 摘要。模型提示词按作者给出的中英文稿生成，不在本地调用翻译器。

| 目标 | 同一镜的开头 | 处理方式 |
|---|---|---|
| Seedance 2.5 文生 | 林舟的右手停在铜钥匙上方，袖口有一圈白线。 | 先写人物和场景，按拍分行，台词与动作末态归入同一拍 |
| Wan2.1 文生 | 贴桌面的固定近景，焦点留在钥匙齿。 | 从机位写到空间、光线、人物与连续动作。图生优先写动态变化 |
| LTX-Video 0.9.8 | Lin pinches the bow of a brass key between the thumb and index finger of his right hand and slides the key to the right. | 英文动作开篇，接入外观、场景与镜头，再推进下一拍。示例保留中文对白“等一下。” |

中文两个目标、英文三个目标和中文连续性绑定共六组均已预览、新建规格、重新捕捉输入并校验来源区间。两份中文文生示例各 169 字符、9 段，绑定连续性后为 240 字符、12 段。英文 LTX 为 514 字符、8 段。Wan 和 LTX 提醒单独核对声音，LTX 同时保留模型档案的适用建议。实测仅覆盖编译、参数和来源，未付费出片，未对生成模型进行画质排名。

## 开源项目比较

固定以下 GitHub 提交以便回查。日期按所查提交的 UTC 时间记录。现有工作室已有任务账、审片账、原子写入、模型档案和输入快照。本轮沿用这些约定，增加本地运行的必要代码。Gitee 检索未取得可核实的同等集成实现，无法据此判断平台上的全部候选。

| 项目及固定版本 | 提交日期 | 许可证 | 采用的做法和取舍 |
|---|---|---|---|
| [Vchitect/VBench](https://github.com/Vchitect/VBench/blob/fd18b3d055cb0fc6f066ca90fe2c3c8cbb698490/vbench/subject_consistency.py) | 2026-08-21 | [Apache-2.0](https://github.com/Vchitect/VBench/blob/fd18b3d055cb0fc6f066ca90fe2c3c8cbb698490/LICENSE) | 依据其主体一致性和[时间闪烁](https://github.com/Vchitect/VBench/blob/fd18b3d055cb0fc6f066ca90fe2c3c8cbb698490/vbench/temporal_flickering.py)评测分开记录时间与语义证据。没有复刻其完整模型链或发布 VBench 分数 |
| [openai/CLIP](https://github.com/openai/CLIP/blob/d05afc436d78f1c48dc0dbf8e5980a9d471f35f6/README.md) | 2026-03-25 | [MIT](https://github.com/openai/CLIP/blob/d05afc436d78f1c48dc0dbf8e5980a9d471f35f6/LICENSE) | 使用可核验的本地视觉和文本特征做余弦对照，单个模型即可覆盖图文及参考图。局部区域仍由用户指定 |
| [FFmpeg/FFmpeg](https://github.com/FFmpeg/FFmpeg/blob/56e11dfd4ee14ee9984f8bce58006dc173835445/doc/filters.texi) | 2026-12-17 | [LGPL-2.1+ 等](https://github.com/FFmpeg/FFmpeg/blob/56e11dfd4ee14ee9984f8bce58006dc173835445/LICENSE.md) | 复用现有命令行和 CUDA 滤镜，保留 PTS 和设备证据，不分发可执行文件。具体构建的许可取决于启用的组件 |
| [microsoft/prompty](https://github.com/microsoft/prompty/blob/b0ddec7363fee1eb952094b233e7c689ea29212f/README.md) | 2026-12-17 | [MIT](https://github.com/microsoft/prompty/blob/b0ddec7363fee1eb952094b233e7c689ea29212f/LICENSE) | 采用输入和目标分离的组织方法。沿用仓库 JSON 结构，不增加模板执行器或新的服务 |
| [Wan-Video/Wan2.1](https://github.com/Wan-Video/Wan2.1/blob/9737cba9c1c3c4d04b33fcad41c111989865d315/README.md) | 2026-03-05 | [Apache-2.0](https://github.com/Wan-Video/Wan2.1/blob/9737cba9c1c3c4d04b33fcad41c111989865d315/LICENSE.txt) | 对照文生、图生、首尾帧的模型和输入职责。保留真实参数，不自动改变扩写开关 |
| [Lightricks/LTX-Video](https://github.com/Lightricks/LTX-Video/blob/50f0aef1297574a4b29acbdb874e3a363a6d5f2e/README.md) | 2026-11-02 | [Apache-2.0](https://github.com/Lightricks/LTX-Video/blob/50f0aef1297574a4b29acbdb874e3a363a6d5f2e/LICENSE) | 依照 0.9.8 配置与自然叙述建议处理动作和条件帧。当前模板要求英文叙述，其他语言的原句对白可以保留 |

Seedance 的版本和模式采用[仓库留档](../references/jimeng-seedance-2.5.md)，没有把内部经验当作实时平台限制。多模态实测只用现有 Python 环境、FFmpeg 与额外下载的本地模型数据，未安装新库。

## 验收与限制

- 45 个 CI 脚本自检均退出 0。原版媒体自检按已有许可用临时合成片，`check_seams` 未配置多段实拍样本目录，跳过该脚本的实景抽帧。
- 在 `STUDIO_TEST_CUDA=1` 下运行 `python -m unittest discover -s tests -q`，264 项通过，较前一轮增加 39 项，含本机 CUDA/NVENC 实机回归。普通 CI 未设置该变量时会跳过该实机用例。
- 23 个无参退出码与 29 处 JSON 接口、88 条触发话术、40 份离线提示词样本、技能体检、旧示例 3/3、连续性示例 5/5、C11 迁移和输入漂移回归通过。
- 新增脚本和测试 Ruff 通过。已跟踪的改动脚本相对基线未新增规则告警，保留原有告警。`git diff --check` 通过。
- 当前仅完成开发工作区修改。没有上传作品、修改全局技能、提交 Git 或发布。真实短剧的误报率、漏检率和编译后的出片改进仍待制作样本验证。
