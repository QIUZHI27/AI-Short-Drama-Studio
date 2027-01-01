# 实片技术检查与图文对照

适用于能取得原片的镜头。先核对原片，再看时间提示和对应区域。实际看过以后才能用 `review_ledger.py mark` 记录验收结论。自动检查不替代逐镜审片、连续性台账或段缝检查。

## 检查原片

已有任务回执时优先按镜号读取。省略 `--attempt` 会取最新尝试，最新尝试未成功时停止，不会悄悄回到旧版。只有单个视频时用 `--video` 和项目内相对路径。

```bash
python scripts/media_qc.py inspect 作品 --unit 第1集 --shot 01 --attempt 2 --save --json
python scripts/media_qc.py inspect 作品 --video 07_分镜/第1集/视频段/01.mp4 --require-audio --json
```

- 技术信号需要 FFmpeg、ffprobe、CUDA 解码及 `scale_cuda` 和支持 CUDA 的 PyTorch。默认 `--device cuda:0`。音轨由 FFmpeg 按原始采样率读出 PCM，各声道峰值和连续近满幅样本等统计在 CUDA 上执行。视频在显卡解码、缩放和计算，经过 NV12 回读再按批上传。未配置 CPU 回退。
- 每次检查第一个视频流和第一个音频流。上限为 30 分钟、120000 帧，单边最高 8192 像素。技术检查默认超时 120 秒，超时或无法确认实际时间戳时不给出部分通过。视频用显示方向和采样宽高比缩放，分析长边最多 448 像素。
- 视频帧号从 1 开始，时间以视频首帧为零，区间左闭右开。逐帧读取 PTS，变帧率片段按实际时间定位。音频按流起点和已解码样本数定位，不能识别所有音轨内部时间戳跳变。`--require-audio` 要求存在音轨，静音留白仍需人工判断。
- `signals.backend` 记录实际设备和运行库，`signals.thresholds` 保留本次阈值，`signals.omitted` 记录超出显示上限的事件数。缺 CUDA、解码失败、缺要求的模型或无法取得证据时返回失败。`ok=true` 只表示完成所要求的技术检查，没有正式验收含义。

| 规则 | 要回看的内容 |
|---|---|
| MS1、MS2 | 连续近黑至少 0.2 秒、平均亮度差极低至少 0.75 秒。核对淡出、静镜和冻结 |
| MS3、MS4 | 相邻画面大幅变化、跳亮后迅速返回。核对正常切镜、闪白和坏帧 |
| MS5、MS6、MS7 | 无音轨、全声道持续近静音、连续三个以上样本接近满幅。听原片判断 |
| MS8 | 音画起止或时长偏差超过 0.1 秒。不能据此判断对嘴 |
| MQ2、MQ3 | 要求的音轨缺失、实测宽高、帧数或帧率与登记输入不同 |
| MQ4、MQ5 | 无法完成所需语义检查、最低分样本的正例未高于反例 |

## 可选的本地语义检查

提供本机 Hugging Face 格式 CLIP 模型目录后开启。仅从本机加载 `model.safetensors`，需要 `config.json`，文字对照还需要对应的分词文件。此路径另需 Transformers、safetensors 和 Pillow。工具不下载模型、不执行远程模型代码。可参考已验证的[模型文件清单](https://huggingface.co/sentence-transformers/clip-ViT-B-32/tree/327ab6726d33c0e22f920c83f2ff9e4bd38ca37f/0_CLIPModel)。

```bash
python scripts/media_qc.py inspect 作品 --unit 第1集 --shot 01 --plan 02_项目文档/_inputs/第1集/质检.json --model-dir 本机模型目录 --sample-count 12 --save --json
```

`--model-dir` 相对于当前工作目录或填写绝对路径。`--plan` 相对于作品根目录。只给模型目录时，将首帧与后续抽样帧对照。指定文字或图片对照时，缺模型会标明未检查。抽样数允许 1 到 32，默认 8。单点取真实首帧，多点尽量覆盖真实首尾，短片可能不足指定数量。技术检查仍扫描全片。

以下计划只在右半身上衣保持在框内时使用。对照文本由作者提供，尽量只改变一个目标特征。参考图来自作品内的独立 PNG、JPEG 或 WebP 文件，坐标按左、上、右、下的顺序归一化至 0 至 1。

```json
{
  "version": 1,
  "require_audio": true,
  "anchors": [
    {
      "label": "外套颜色",
      "positive": "a person wearing a blue jacket",
      "negative": "a person wearing a red jacket",
      "roi": [0.45, 0.12, 0.95, 0.7]
    }
  ],
  "references": [
    {
      "label": "领口与袖口",
      "path": "资产/外套.png",
      "roi": [0.45, 0.12, 0.95, 0.7],
      "reference_roi": [0.1, 0.1, 0.9, 0.9]
    }
  ]
}
```

`semantics.evidence` 给出逐点分数、均值、最低帧与时间。文字项采用正例余弦减反例余弦，图片与首帧采用余弦相似度。不同类型的分值不能互相比大小，也不能解释成正确率。`effective_roi` 是中心裁剪后模型实际看到的区域。人物移动、遮挡、构图变化或过小的手部都可能让分数失真。该工具不做人脸身份认证、手指数目判定、对白转写或唇形同步判定。

## 本地回看与复核

`--save` 将 `report.json` 和 `index.html` 放入管理目录下的 `_eval/media/报告指纹/`。新短剧用 `02_项目文档/`，新短片用 `02_项目/`，旧工程已有根级 `_eval/` 时沿用原位。回看页通过相对路径打开原片，浏览器须支持视频编码。报告含原片路径、镜号、模型指纹、对照标签与检查结果，应随作品保密。

先点“需要复查”中的时间或抽样最低分。看到“已定位”后再对照画面。绿色观察框按视频实际显示区域绘制，可手动隐藏。播放或拖离该时间点后，观察框自动收起。音轨超出画面的区间会保留原始时间提示。

“上一处”和“下一处”按时间浏览当前展开的定位点，重合时间只停一次。展开“查看采样点”可逐个检查。浏览器定位可能有偏差，精确核对请以报告中的帧号、时间戳与原片为准。

```bash
python scripts/media_qc.py verify 作品 --report-id 报告指纹 --json
python scripts/studio.py check 作品 --media-report 报告指纹 --incremental --json
```

独立 `verify` 复核原始尝试、原片、质检计划、参考图、报告指纹及回看页，不重新推理，也不替代原结论。新报告以 `page_version` 指定模板，v4.5.0 的报告按原模板逐字节复验。保留报告和网页原件，需要新版界面时另跑 `inspect --save`。`studio.py check` 每次实查指定报告，要求报告绑定该镜最新成功回执，支持重复传 `--media-report`。直接用文件名生成的报告只供单独复查。省略报告参数不会自动扫描或启动推理。
