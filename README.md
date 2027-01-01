<h1 align="center">AI 短剧与短视频工作室</h1>

<p align="center">把一段小说拆成分集剧本，给每一镜写提示词，出片后查到这一版用了哪张图、改了哪句话。</p>

<p align="center">
  <a href="#安装与试跑"><strong>安装与试跑</strong></a> ·
  <a href="https://github.com/QIUZHI27/AI-Short-Drama-Studio/tree/main/examples/demo-v3">完整示例</a> ·
  <a href="SKILL.md">技能手册</a> ·
  <a href="https://github.com/QIUZHI27/AI-Short-Drama-Studio/releases/latest">已发布版本</a> ·
  <a href="LICENSE">MIT</a>
</p>

## 一场戏，九个镜头

> 顾寒冒雨走入破败茶棚，将长剑横放在朽木桌上。刀疤从暗处现身，两人对峙。

《雨夜茶棚》的[剧本](https://github.com/QIUZHI27/AI-Short-Drama-Studio/blob/main/examples/demo-v3/04_剧本/第1集/剧本.md)写到「两人对峙」就收场了。[分镜表](https://github.com/QIUZHI27/AI-Short-Drama-Studio/blob/main/examples/demo-v3/07_分镜/第1集/sb.json)里，第 6 镜让油灯在两人之间摇曳，第 7 镜切到顾寒按上剑柄的手，第 9 镜退到雨中，只留下窗内的两道剪影。

把原文或作品目录交给支持 Agent Skills 的助手，可以从任一步开始。

| 想做什么 | 可以直接这样说 |
| --- | --- |
| 小说改短剧 | 把这段小说改成 6 集短剧，先给我分集大纲，每集结尾留一个悬念。 |
| 60 秒内短视频 | 把茶棚对峙写成 30 秒竖屏脚本，列出每一镜的画面、声音和时长。 |
| 接着改已有作品 | 第 2 集改成顾寒没有拔剑，找出受影响的分镜和提示词，其他镜头先保留。 |
| 检查连续性 | 上一集铜钥匙换到了左手，帮我查下一集第一次出现时还在不在左手。 |
| 比较两次出片 | 隐藏版本名，把两版放在一起看。先判断哪版松手时碗能稳稳落桌，再看改词和成本。 |

视频复刻另有[七步流程](SKILL.md)。切镜、提示词和换人生成依次需要外部技能 `shot-cut-calibrator`、`viggle-remake-prompt`、`viggle-first-pass-automation`。切点要先确认，一采完成后既看整片，也逐段复核。

## 安装与试跑

**本份源码为 v4.10.1。** 可按下方步骤从源码安装，也可以从 [Releases](https://github.com/QIUZHI27/AI-Short-Drama-Studio/releases/latest) 下载 `ai-short-drama-studio-v*.zip`，解压后把技能文件夹放进宿主的技能目录。

本版支持[重复登记保护、旧任务核销和定稿联合验收](references/generation-quality.md#登记与回看)。已有工程无需批量迁移。启用 `--request-id` 或 `settle` 前，请先升级共用这本账的所有客户端，旧版会忽略请求号或漏计核销费用。

用 Python 3.12 在源码目录试跑。示例随源码提供，以下检查和提示词预览无需模型或 API 密钥，不向生成平台提交任务。

```bash
git clone https://github.com/QIUZHI27/AI-Short-Drama-Studio.git
cd AI-Short-Drama-Studio
python scripts/studio.py status examples/demo-v3
python scripts/studio.py check examples/demo-v3
```

`status` 显示进度和下一步。`check` 核对分镜、素材引用和剧本，示例应有 **3 项通过**。提醒会保留，方便回看。

在 PowerShell 或 Bash 中执行以下命令，将技能装到当前用户的 Agents 目录。第一行预览差异，第二行执行安装。更新已有技能时会先备份，默认保留目标独有文件。

```bash
python scripts/sync_entity.py "$HOME/.agents/skills/ai-short-drama-studio" --dry-run
python scripts/sync_entity.py "$HOME/.agents/skills/ai-short-drama-studio"
```

## 新作品从选择文件夹开始

直接说“我要做短视频”“我要做短剧”或“我要做带货视频”。工作室先请你给出这部作品的完整文件夹路径。可以用一个新路径或已有空文件夹，已经给过路径就会直接使用。

工作室会在这里建好空文件夹，再列出[每类素材的实际投放位置](references/project-files.md)。例如短视频的文案放在 `01_资产/脚本资料/`，短剧原著放在 `01_原始素材投放区/原著/`，带货视频的商品照片放在 `01_资产/商品原图/`。只放已有资料，每份放一次，空缺的可以留着。

回复 **“已放好”** 后，工作室会核对原件。遇到重复、同名冲突或明显错投，会列出具体路径和处理建议，等你核对后再建档。也可以回复 **“暂无素材”** 或 **“只用已给内容”**。建档后，管理目录的 `brief.md` 列出收件清单、使用范围和投放位置。已有剧本、分镜原件留在投放区，接着做时能看到已收到哪些稿件。空模板不算制作进度。

## 接着做已有作品

在对话中给出作品目录，可以直接说“第 2 集做到哪了”“哪些任务还没回执”或“还有哪些镜头没审”。这些查询只读取现有记录，不发起生成。

在当前源码的技能根目录运行，把 `作品目录` 替换为实际路径。

| 现在想做什么 | 可直接试的命令 | 会看到什么 |
|---|---|---|
| 找散落和重复的文件 | `python scripts/studio.py files "作品目录"` | 只读盘点，列出建议去向、相同内容、需人工核对的文件与阻断冲突 |
| 核对版本与引用 | `python scripts/studio.py files "作品目录" --refs --json` | 核对实际播放文件、审核记录、分镜、任务及历史文件去向 |
| 隔离历史片段 | `python scripts/studio.py archive "作品目录" --isolate "04_分镜/历史版本/片段/段01/v001.mp4"` | 预览位置与批次，保留历史回执 |
| 暂停整部作品 | `python scripts/studio.py archive "作品目录" --project` | 预览原位封存，保留所有片段、成品、审片入口和原始回执 |
| 隔离废弃样片 | `python scripts/studio.py archive "作品目录" --file "04_分镜/废弃/未采用.mp4"` | 预览单文件隔离，有引用时保留原位 |
| 找回归档 | `python scripts/studio.py archive "作品目录" --list` | 看批次号，再按[封存与恢复](references/project-files.md#封存与恢复)逐批核验和恢复 |
| 只看下一步 | `python scripts/studio.py status "作品目录" --brief` | 推荐动作、原因、文件位置与下一条命令 |
| 专心修第 2 集 | `python scripts/studio.py check "作品目录" --episode 2 --brief` | 本集稿件和清单的失败位置，也会检查共用素材、连续性和任务回执 |
| 把进度交给同事 | `python scripts/studio.py board "作品目录" --check` | 按命令输出打开看板。新短片在 `02_项目/.studio/board.html`，新短剧在 `02_项目文档/.studio/board.html`，旧看板沿用原位。即使检查失败也会生成看板 |
| 定稿前核对 | `python scripts/studio.py board "作品目录" --require-review` | 全项目检查加逐镜验收记录。仅生成本地快照，不会对外发布 |

**整理已有作品。** 新短片的脚本和字幕放在 `03_脚本/`，短剧则放在 `04_剧本/第N集/`。共用素材按引用名复用，台账、配置、看板和历史集中在各自的管理目录。先按[文件归属表](references/project-files.md)核对上面的 `files` 计划。关闭写入程序并备份后，可加 `--apply` 归类可确认的文稿和字幕。内容相同的误放件移入本批历史，保留主片和回执引用，遇到冲突整批不动。

看板是离线快照，作品有改动时请重新生成。短剧、短片按产物显示十段进度。复刻请用 `board "作品目录"` 查看七步记录，`--require-review` 不适用。切片确认、整片与逐片审核仍由用户在外部技能中完成。详见[接续与检查](references/studio-workflow.md#二十段与产物)。

## 打开本地审片页

1. **从看板定位问题。** 点“查看修复建议”，再点集号回到分集表。修好后选中并复制命令框中的复查命令，替换作品目录再运行。看板本身不执行命令。
2. **核对整片和片段。** 普通片和短剧先用 [`versions.py submit` 明确送审版本](references/segment-review.md#三逐段审核流程)。审核入口只播本轮有效片段与整片，驳回和过期记录从历史对比页查看。终审通过后，普通短片用 `versions.py deliver`，带货用 `commerce.py package`，工程与播放入口引用同一份核准文件。 新短片按[交付目录](references/short-video-studio.md#七发布台单条短视频的交付不止成片)归类。`05_最终成片/` 只留一份已验收的完整 MP4，工程候选在 `04_分镜/成片/`，发布资料在 `06_发布/`。短剧用 `python scripts/dual_review.py "作品目录/07_分镜" --all`，打开 `07_分镜/审核/双轨审核总入口.html`。普通短视频用 `python scripts/dual_review.py "作品目录/04_分镜"`，打开 `04_分镜/审核/双轨审核.html`。先看接缝，再按段号或文件名找片。每个文件都有临时清单，刷新即清空。[双轨审核说明](references/segment-review.md#五双轨审核重要)列出了各轨检查项。
3. **定位细节。** [实片复核](references/media-qc.md#本地回看与复核)按时间点回看，可切换观察框。[双片盲评](references/evaluation-workflow.md#双片盲评)支持同步拖动和单侧听音。[带货审片](references/commerce-media.md#环境和复核)可筛出含报价或主张的镜头，点时间段对照原件与证据。

用支持对应视频编码的浏览器打开页面即可。审片页使用本机媒体，请保留页面与素材的相对位置。页面上的勾选、播放和偏好选择都不会写入正式审片记录。

## 做一条能核对商品证据的带货短片

手动运行时，在技能根执行以下命令。将“活动/A”替换为用户指定的基准片完整路径，作品放在技能目录外。

```bash
python scripts/studio.py route "给这款水杯做两版15秒带货视频"
python scripts/studio.py route "给这款水杯做两版15秒带货视频" --root 活动/A
python scripts/studio.py prepare 活动/A --form short --profile commerce --target 15
```

按提示放好素材后再运行下一条核对命令。确认实际资料后按返回的 `init` 数组建档。工作室按[商品与脚本样例](references/commerce-script.md)整理商品卡、授权素材、逐句证据和分镜，再执行脚本检查。

```bash
python scripts/studio.py prepare 活动/A --form short --profile commerce --target 15 --materials ready --json
```

执行返回的完整 `init` 数组。在建档后填写工作稿和商品卡，再运行脚本检查。

```bash
python scripts/commerce.py check 活动/A --stage script --json
```

只交脚本可以停在这里。需要成片时，按[带货流程](references/commerce-video.md)核对报价和音画，渲染使用 FFmpeg、CUDA 与 NVENC。逐段、整片、商品和披露方式全部核对后才能打包。要比较两版开场，使用[单变量扩版和复盘](references/commerce-campaign.md)。命令只处理本地文件，不会自动花费、上传或发片。

## 为不同模型写同一镜

在[编译示例](https://github.com/QIUZHI27/AI-Short-Drama-Studio/tree/main/examples/prompt-compiler)里，Seedance 按动作节拍组织画面和对白，Wan 把机位、空间和动作写成连续叙述。LTX 需要作者提供英文叙述，编译时保留原句对白。

```bash
python scripts/prompt_compiler.py compile examples/prompt-compiler --intent intent.zh.json --target seedance.json --include-content
python scripts/prompt_compiler.py compile examples/prompt-compiler --intent intent.zh.json --target wan.json --include-content
python scripts/prompt_compiler.py compile examples/prompt-compiler --intent intent.en.json --target ltx.json --include-content
```

以上命令只预览。去掉 `--include-content` 可隐藏完整输入。确认后用 `--output` 新建输入文件，按[编译与追踪指南](references/generation-quality.md#从镜头意图编译模型稿)登记实际提交的模型版本、参数、参考素材顺序和回执。

## 从改稿到审片

| 制作时的问题 | 从哪里查 |
| --- | --- |
| 改了一场戏，需要重查哪些镜头？ | 用 [`studio.py check 作品 --incremental`](references/evaluation-workflow.md#增量检查) 复查改动，[连续性台账](references/continuity-log.md)按镜追踪人物、道具和状态变化。 |
| 改词解决了什么问题？ | 用 [20 组原稿与改稿](references/generation-quality.md#离线评测)核对文字规则。手指松开后碗还粘在手上，可查 F19 的[改词示例](references/evaluation-workflow.md#改词示例)。 |
| 为什么同一镜这次变了？ | 通过[生成记录](references/generation-quality.md#定位变化)比对实际输入、参考图内容和顺序，定位单镜改词或成片替换。 |
| 登记超时，会不会记两次钱？ | 先用 `task_ledger.py recover 作品 --json` 对账。已用请求号的登记可[按原号重试](references/generation-quality.md#登记与回看)，被替换的旧任务单独核销。 |
| 定稿时，怎么确认通过的是最新一版？ | 实际看过并[逐镜登记](references/generation-quality.md#审片与复评)后，运行 `studio.py check 作品 --require-review --json`。未审、改判、回执或原片不符都会阻止通过。 |
| 哪几秒值得回看？ | [实片质检](references/media-qc.md)标出疑似黑帧、冻结、闪变、静音和音画时长偏差。加 `--save` 生成回看页，可选本地 CLIP 对照文字、参考图和采样帧。 |
| 哪版更值得保留？ | 对有回执的同镜两版做[匿名双片盲评](references/evaluation-workflow.md#双片盲评)，再按[改词策略](references/evaluation-workflow.md#改词策略复核)复核偏好、首轮可用率和每可用秒积分。 |

试跑[两集八镜示例](https://github.com/QIUZHI27/AI-Short-Drama-Studio/tree/main/examples/continuity)和提示词评测，查看一把铜钥匙的去向、单镜写作要点和 F19 的修改建议。

```bash
python scripts/studio.py check examples/continuity
python scripts/continuity.py history examples/continuity --entity prop.铜钥匙
python scripts/continuity.py brief examples/continuity --unit 第1集 --shot 3
python scripts/prompt_eval.py run examples/prompt-craft/eval-cases.json
python scripts/prompt_eval.py catalog --symptom F19
python scripts/generation_trace.py preview examples --input-spec prompt-craft/seedance25.example.json --symptom F19
```

**检查原片**需要 ffprobe、支持 CUDA 解码和 `scale_cuda` 的 FFmpeg，以及支持 CUDA 的 PyTorch。自动检查只提示需要回看的片段，正式验收由审片人记录。详见[环境、阈值与检查范围](references/media-qc.md)。

---

[制作流程](references/stage-router.md) · [短视频指南](references/short-video-studio.md) · [命令行接口](references/cli-contract.md) · [视频反推工具](tools/README.md) · [ComfyUI 工作流](workflows/README.md)
