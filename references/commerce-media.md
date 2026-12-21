# 单品短视频剪辑与商品核验

适用于新六目录的竖屏短片。先在商品卡中登记 SKU、授权、证据与素材指纹，再把脚本镜号绑定到画面。本流程只处理本地文件。云端或本地生成片须先通过工作室的当前成功回执检查。

## 从剪辑单到成片

以下命令在技能根运行，把“作品目录”换成短片工程。

```text
python scripts/commerce.py edit 作品目录 --json
python scripts/commerce.py render 作品目录 --json
python scripts/commerce.py render 作品目录 --apply --json
python scripts/commerce.py check 作品目录 --stage release --json
```

1. `edit` 只核对脚本时间轴、绑定、原件指纹、输出帧边界、连续实拍和音轨安排。不调用媒体工具，不写文件。
2. `render` 只读预览，使用 `ffprobe` 检查每个实际使用的原件、帧数、帧率和音画长度。返回的路径是预定落点。预览通过尚未检验 GPU 编解码和字体。
3. `render --apply` 运行本机 FFmpeg，写入通过完整解码复验的竖屏成片、剪辑单、独立文字层、审核页和合成收据。相同版本已有完整收据时，复验后直接复用。发现无收据的同名成片、损坏或被替换的产物会停止，须核实并备份原件后另行处理。
4. `check --stage release` 复核当前版本和完整解码。缺审批、包装、披露等仍会阻止交付。查看进度时可按当前素材、脚本、收据与各产物的 SHA-256 快速校验，无需重跑解码。此模块不代写审核意见、不接入账号、不对外发送。

## 时间轴与素材

`02_项目/commerce/plan.json` 中的示例片段仅说明字段，须另行填写完整商品、脚本、主张、报价与展示窗口。示例前两镜各 2 秒，共用 24 fps 母片，末镜用实物图。

```json
{
  "audio_master": "host",
  "offer_shots": ["03"],
  "bindings": [
    {"unit":"本片","shot_number":"01","purpose":"操作","source":"capture","asset_id":"take","claim_ids":["C1"],"proof_group":"open","start_frame":0,"end_frame":48},
    {"unit":"本片","shot_number":"02","purpose":"结果","source":"capture","asset_id":"take","claim_ids":["C1"],"proof_group":"open","start_frame":48,"end_frame":96},
    {"unit":"本片","shot_number":"03","purpose":"选款","source":"image","asset_id":"front","claim_ids":["C2"],"price_text":"19.90元（满两件）"}
  ]
}
```

| 镜头 | 填写与检查 |
|---|---|
| 实拍 `capture` | 填母片从 0 开始的整数帧，含 `start_frame`，不含 `end_frame`。时间轴按秒，源帧按母片自身帧率。比如 30 fps 母片前两秒取 [0, 60)，输出 48 帧。禁止靠变速或尾帧停住掩盖素材不足。 |
| 连续证明 `proof_group` | 同组至少两个相邻实拍镜头，素材编号一致，上一镜出点等于下一镜入点。是否同一件实物、动作完整、无预先剪接仍由人看原件确认。 |
| 原图 `image` | PNG、JPEG 或 WebP，不填源帧。画面等比缩放居中补边，不裁掉包装，不推测背面或生成操作。 |
| 生成 `generated` | 填 `job_id`，由工作室用成功回执关联本地视频，不手填 `asset_id`。可选同样的帧区间。未指定时从第 0 帧按镜头时长截取。不得用于实测证明。 |
| 主音轨 `audio_master` | 选择一条 `audio` 或 `capture` 的音轨。要求从零开始、与整条片长对齐，允许一帧封装误差。穿插补画面时不拼接各段声音。主轨为 AAC 时直拷，其他受支持音频由 FFmpeg 编至 AAC。静音片显式填 `null`，所有口播单元格留空，成片无音频流。 |
| 文字层 | 脚本字幕放 ASS 的 Sub 层。有效报价指定 `offer_shots` 与逐镜 `price_text`，按完整金额与条件放 Offer 层。单层最多两行，拒绝 ASS 覆盖指令。两层都烧录进 MP4。调整报价文字需重新渲染，普通包装文案可独立复核。 |

## 环境和复核

本地需支持 CUDA、`scale_cuda`、`pad_cuda`、`h264_nvenc`、`ass` 与 `volumedetect` 的 FFmpeg，以及 `ffprobe`、可用的 NVIDIA 编解码设备和中文字体。旋转素材还需 `transpose_cuda`。视频解码、等比缩放、补边、H.264 编码和成片解码验证走 GPU。静图读取、字幕栅格化、音频和封装由 FFmpeg 处理。无 CPU 视频编码回退。建议固定帧率、方形像素、单一画面和单条音轨的标准 SDR MP4。检查会拒绝异常帧率、超 30 分钟输入、超 8192 像素单边或不可识别时长的素材。

| 输出 | 用途 |
|---|---|
| `04_分镜/成片/commerce-<版本>.mp4` | 1080×1920，24 fps，H.264，yuv420p。核对容器、实际解码帧数与时间轴。带声片核对 AAC、样本长度、起点和峰值，峰值不高于 −60 dB 会拦截。 |
| `04_分镜/审核/<版本>/index.html` | 本机打开。播放整片检查节奏、接缝和原声。逐镜按钮定位同一条最终 MP4 的区间，可点击素材编号查看原件。核商品款式、标签、数量、动作、字幕和价格条件。浏览器定位仅供回看，精确裁切以剪辑单帧号为准。 |
| 同目录的 `timeline.json` 和 `layers.ass` | 逐镜追溯画面、音轨、来源、证明组与文字。由脚本和商品绑定生成，改动应回到源文件。 |
| `02_项目/commerce/render-<版本>.json` | 保存完整版本指纹、编码后端、各产物相对路径和摘要、成片媒体参数。文件名版本取 SHA-256 前 16 位，对账使用完整摘要。 |

主音轨检查无法辨认实际说了什么。逐句听是否漏读适用条件，确认无过期原声或硬字幕。比较商品基准图与成片，复核包装遮挡、变形、字幕位置和平台控件。页面及收据仅供内部审核。
