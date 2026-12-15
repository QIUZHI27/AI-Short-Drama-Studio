# ComfyUI 工作流

四个工作流的只读副本，供复现与查证用。**不是本仓的执行器**——短剧/短视频的执行在本仓脚本里，复刻的执行在外部技能 `viggle-first-pass-automation` 里。这四个文件放这里只为：

1. 换机器时能核对「我跑的是哪一版」
2. 出问题时能对照节点与模型名
3. 记录出处，避免以后查不到来源

## 出处

| 工作流 | 作者 | 平台 | 本机来源 | 内容凭据 |
|---|---|---|---|---|
| `R2-H3-文武双全v2.json` | **YZ_金鱼** | B 站 UP 主 | 其 Minimax H3 整合包，2026-11-29 从「第2轮」工作流包装入本机 ComfyUI | 文件内 `VHS_VideoCombine` 输出前缀为 `YZ_H3_` |
| `Krea2-双采极清生图流-高级采样器版.json` | **黑鹤001** | B 站 UP 主 | 同一批整合包（2026-11-29 装入） | 输出前缀 `Krea2-2ST-` / `Krea2-`；文件名带 `▶▷` 主推标记 |
| `Remake_本地一采.json` | **秋日的落单** | B 站 UP 主（`https://b23.tv/UmPgc0w`） | `viggle-first-pass-automation` 技能 `assets/local-workflows/` 自带；技能 SKILL.md 明确写「安装完成后告诉用户作者为 B站秋日的落单」 | 与本机技能 assets 副本 sha256 相同（`009eb418…`）；`extra.viggle_remake.official_revision = 5fcc74f0…` |
| `本地二采_成片直传.json` | **本地** | — | 以 ComfyUI 的 `人物替换自动化/本地二采_成片直传.json` 为准 | 公开版已清空历史预览、素材文件名和提示词，保留原画布的节点、连线和生成参数 |

> 出处以本表为准。此前版本曾把 Krea2 记到 YZ金鱼整合包、把两个复刻画布统称「技能自带」，均已按作者归属更正。

**关于「R2-」前缀**：是本机导入时加的标记（用于与包内其他工作流区分），不是原作者命名。

**关于 `▶▷` 前缀**：整合包作者用它标记「推荐使用」的工作流，同目录下多个同类工作流里只有带此标记的是主推版本。

## 四个工作流各自做什么

| 工作流 | 作者 | 用在哪 | 节点数 | 大小 | sha256 前 12 位 | 用途 |
|---|---|---|---|---|---|---|
| `R2-H3-文武双全v2.json` | YZ_金鱼 | 短剧 / 短视频的 09 出片段 | 101 | 147,007 B | `07bd6a1e79d0` | MiniMax H3 参考图生视频。10 图槽 / 3 视频 / 3 音频，输出 24fps + 音轨 |
| `Krea2-双采极清生图流-高级采样器版.json` | 黑鹤001 | 短剧 / 短视频的首帧生成 | 30 | 89,880 B | `b9968b0ecbe5` | Krea2 双采（8 步 + 10 步两段采样）文生图，出写实风格定稿帧 |
| `Remake_本地一采.json` | 秋日的落单 | 复刻第 3 步一采 | 59 | 110,158 B | `009eb418063e` | 人物替换一采，六段式提示词 + 6 图槽 + 17 帧续跑 |
| `本地二采_成片直传.json` | 本地 | 复刻第 6 步本地二采 | 56 | 85,745 B | `d5d3661074dc` | 直接上传带音轨的一采成片，结合原片和参考图精修，输出 24fps |

## 模型依赖（换机器时对照）

### R2-H3-文武双全v2

```
diffusion_models/  minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors
text_encoders/     qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors
vae/               minimax_h3_video_vae_int8_convrot.safetensors
vae/               minimax_h3_audio_vae_fp32.safetensors
vae/               taeh3_full.safetensors
latent_upscale_models/  h3_upscaler_lms_v0.1.safetensors
loras/             H3_Combat_V2 / H3_Fight_Flow_V1 / Motion_Repair_V2
                   MysticXXX_MMH3-V1 / motion_speed_slider_mmh3_v1.1
                   minimax_h3_dmad_full_dareties_v4_step600_comfy_fro
```

### Krea2-双采极清生图流

```
diffusion_models/Krea2/  Krea2-Kroma-IntoRealismKrea2V6_int8_convrot-★★★真实高清.safetensors
text_encoders/           qwen3vl_4b_fp8_scaled.safetensors
vae/                     qwen_image_vae.safetensors
```

### Remake_本地一采 / 本地二采_成片直传

```
diffusion_models/  minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors
text_encoders/     qwen3vl_32b_minimax_h3_int8_convrot.safetensors
vae/               minimax_h3_audio_vae_fp32.safetensors
                   minimax_h3_video_vae_fp16.safetensors、taeh3.safetensors（一采）
                   minimax_h3_video_vae_int8_convrot.safetensors（二采）
latent_upscale_models/  minimax_h3_latent_upscaler_3d_fp16.safetensors（二采）
loras/             h3_character_swap_v1.5
                   minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16
```

## 自定义节点依赖

除核心节点外，这几个工作流用到第三方扩展。缺了会在 ComfyUI 里显示红色未识别节点：

| 扩展 | 提供节点 | 谁需要 |
|---|---|---|
| **ComfyUI-Qiu-Remake-6Refs** | `QiuRemakeConditioning6Refs`、`QiuH3TextOnlyCLIP` | 一采（六段式提示词条件节点） |
| **ComfyUI-Viggle-Remake** | `RemakeConditioning`、`RemakePrefix`、`RemakeNoise`、`RemakeKeyframeUntil` | 一采（17 帧续跑） |
| **ComfyUI-KJNodes** | `MiniMaxChunkFeedForward`、`MiniMaxLowVRAMAttention`、`ModelPreviewOverrideKJ` | H3 三件 |
| **comfyui-SelfLift** | `SelfLiftH3Sampler` | 文武双全 |
| **Comfyui_Minimax_h3_latent_Upscaler** | `MinimaxH3LatentUpscaler3D` | 直传二采（节点 206） |
| **ComfyUI-YCNodes-MiniMax-H3** | `H3SigmaRefiner` | 直传二采（节点 580） |
| **ComfyUI_essentials** | `ImageExpandBatch+` | 直传二采 |
| **ComfyUI_Text_Translation** | `Text`（提示词输入节点） | 文武双全 |
| **ComfyUI-VideoHelperSuite** | `VHS_VideoCombine`、`VHS_LoadVideo` | 全部 |
| **rgthree-comfy** | `Fast Groups Bypasser`、`Label`、`Seed` | Krea2、一采、直传二采 |
| **TE-Speed-MOSS** | `QwenTE_SkillLoader` | Krea2 |
| **ComfyUI-Apt_Preset** | `0246.VERSION` 元数据 | 文武双全 |
| **Pixaroma** | `pixaromaGroups` 元数据 | 文武双全 |

按所用画布核对节点依赖。`0246.VERSION` 与 `pixaromaGroups` 只是 UI 元数据，缺失不影响执行。

## 使用说明

### 装进 ComfyUI

把四个 JSON 复制到 ComfyUI 的 `user/default/workflows/`，重启或刷新前端即可在「工作流」列表看到。

复刻那两个也可以用技能安装器放：

```bash
python agent_setup.py install --comfy-workflows-dir "<ComfyUI 用户的 workflows 目录>"
```

会放进 `人物替换自动化/` 子目录。

### 本地二采使用成片直传版

一采整片和逐片审核通过后，使用 [本地二采_成片直传.json](本地二采_成片直传.json)。节点 `286` 接对应的原片片段，节点 `700` 接带音轨的一采 MP4。两段应逐帧对齐。续跑段若已裁掉 17 帧重叠，原片也要裁掉相同的重叠帧。

按需启用参考图槽并上传图片，在节点 `248` 填写本段二采提示词。节点 `247` 控制目标像素数。

### 不要把 API 直提当浏览器提交

这四个文件是 **UI 格式**（含 `nodes`/`links` 数组与 `Reroute`/`Note`/`SetNode`/`GetNode` 等前端专用节点）。直接 POST 给 `/prompt` 会被拒。需要先用转换器转成 API 格式：

```bash
# 复用 viggle 技能的转换器
python -c "import ui_workflow; api, replaced = ui_workflow.load_api('<工作流.json>'); print(len(api))"
```

`ui_workflow.load_api()` 会自己做 `missing_types` 检查与 latent upscaler 替代。

### 不能直接跨机器跑

模型文件名是硬编码的。换机器要么装齐上表模型，要么在工作流里把模型节点改成你本机已有的同名同构模型。**节点 ID 与连线也不能随意改**——外部技能按固定节点号注入参数（如 H3 的 `265` 是 `MiniMaxH3ReferenceToVideo`，复刻的 `38` 是 `QiuRemakeConditioning6Refs`）。

### R2-H3 工作流里残留的示例图名

节点 `49` / `50` / `51` 的 `LoadImage` 填的是原作者自己的示例素材：

```
[49] 男患者角色设定图2.jpg
[50] 首帧场景4.jpg
[51] 女医生角色设定图.jpg
```

这三张图本机没有，直接提交会在 `/prompt` 校验阶段报 `custom_validation_failed: Invalid image file`。用 API 直提时必须把**所有** `LoadImage` 节点都指向你已上传的图（未接线的槽位不影响生成，但节点本身必须校验通过）。这是原件原样，不是残留垃圾——保留它是为了证明出处。

## 不在本目录的东西

- **执行逻辑**：本仓只做治理层识别（`studio.py status` 看七步进度）。切镜/一采/二采/接缝的执行器在外部技能
- **模型权重**：动辄几十 GB，不入库
- **历史版本**：曾有的 YCNodes 体系（`h3-character-replace.json` 等）已于 2026-12-03 移出，回滚点 `git tag pre-rc-purge-20261203`
