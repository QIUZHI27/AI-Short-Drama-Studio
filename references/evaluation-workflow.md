# 从改一镜到实片复评

本指南衔接[生成与评测指南](generation-quality.md)。先用真实送出的输入、回执和原片建立证据，再比较改词效果。所有命令都在本地运行，不会自动生成或付费。

## 目录

- [增量检查](#增量检查)
- [模型预检](#模型预检)
- [改词示例](#改词示例)
- [双片盲评](#双片盲评)
- [正式审片和校准](#正式审片和校准)
- [改词策略复核](#改词策略复核)
- [数据与退出码](#数据与退出码)

## 增量检查

```bash
python scripts/studio.py check 作品 --incremental --jobs 4 --json
python scripts/studio.py check 作品 --jobs 4 --json
```

第一条用于反复改稿，第二条是默认的全量复核。第一次运行增量检查要建立摘要，小项目、只检查一次或改动很多时可能更慢。工作区代码和作品文件均可信时才复用缓存。最终交付和来源不明的项目用全量检查。

| 检查项 | 会使缓存失效的输入 |
|---|---|
| 分镜 | 当前分镜文件及传入的同集剧本。场次改动要重新检查 C11 |
| 剧本 | 当前剧本的内容、路径和调用选项 |
| 提示词 | 对应正文或表格、检查口径与解析逻辑 |
| 素材引用 | 文本中的引用名与素材路径清单。更换同名图片的实际内容由生成追踪检查 |

同路径、同长度和同修改时间也要重算相关内容指纹。规则、依赖脚本、解释器或检查参数变化会令相应缓存失效。`cache.hits` 是复用数，`misses` 是重新执行的可缓存项数，`bypassed` 是始终实查的项数。清单、生成输入、实片、时长预算等动态检查保持实查。无法原样恢复的告警、失败和超时不入缓存。

增量缓存与制作看板共用 `.studio/`。新短剧使用 `02_项目文档/.studio/check-cache.json`，新短片使用 `02_项目/.studio/check-cache.json`，根目录已有 `.studio/` 的旧工程沿用原位。缓存只保存摘要和数值，损坏或写入失败时不影响本次检查结论。它不提供身份验证，禁止把别人提供的缓存当成审片证据。

## 模型预检

在源码仓库中可直接运行以下三条示例，安装后的技能请换成自己的项目和规格。路径相对各自的项目根目录。

```bash
python scripts/generation_trace.py preview examples --input-spec prompt-craft/seedance25.example.json --symptom F19
python scripts/generation_trace.py preview examples --input-spec prompt-craft/wan21.example.json --json
python scripts/generation_trace.py preview examples --input-spec prompt-craft/ltx098.example.json --json
```

`preview` 自动按 `model`、`model_version` 和 `parameters` 选择规则。JSON 给出 `profile`、`mode`、`pinned`、`guidance`、`findings` 和 `repairs`。`--symptom` 可多次传入已观察到的 F 编码。只提出修订和复查动作，不覆盖原稿。

| 档案 | 用于识别的参数 | 优先检查和写法 |
|---|---|---|
| `seedance-2.0`、`seedance-2.5` | `model=seedance`，版本 `2.0` 或 `2.5`。`parameters.mode` 按真实入口选 `t2v`、`m2v` 或 `first_last_frame` | 文生先写人物与空间。多素材先给每张图分工，核对 `@图片1`、`@视频1` 等同类序号和参考用途。时长、数量和长度按本仓历史记录提示 |
| `wan2.1` | `model=Wan2.1`，版本 `2.1`。`parameters.task` 可选 `t2v-1.3B`、`t2v-14B`、`i2v-14B`、`flf2v-14B` | 核对 `size` 与具体任务。图生重点写变化，首尾帧写中间路径。`4n+1` 帧仅作建议。启用扩写时，另核实最终送入模型的文字 |
| `ltx-video-0.9.8` | `model=LTX-Video`，版本 `0.9.8`。记录 `parameters.pipeline_config`、媒体路径、条件起始帧和强度 | 动作按时间顺序连成一段。检查条件图顺序和帧号、填充与裁切、短稿自动增强。原实现按空白分词，中文字符数不能直接代替词数 |

模型与版本冲突、未支持的新版本会显示 `unknown`，不能用 `--profile` 把别的版本强行套入。Seedance 建议来自[本仓留档](jimeng-seedance-2.5.md)，不宣称是当前平台硬限制。

仅当实际入口确实使用指定提交的上游脚本，才将 `provider` 写成以下值，支持完整提交号或前 7 位。自行封装、云平台或其他分支按真实提供方填写，不能借填标识开启严格检查。

- `Wan-Video/Wan2.1@9737cba9c1c3c4d04b33fcad41c111989865d315`
- `Lightricks/LTX-Video@50f0aef1297574a4b29acbdb874e3a363a6d5f2e`

例如 Wan 1.3B 文生误选 `1280*720`，固定官方入口的预检会失败，其他入口提示复核。LTX 使用条件媒体时，`references` 应依次记录实际 `input_media_path`（若有）和 `conditioning_media_paths`，每项都须指向项目内原件。上游脚本检查不能证明本机安装与声明相符。

## 改词示例

**同一镜发现 F19 手部与道具脱节。** 原稿为“顾寒把碗推给对方”。先核对参考图和实际接触位置，再按模式选择一个修订重点。

| 场景 | 示例改稿 |
|---|---|
| Seedance 多素材 | @图片1 只定顾寒的衣袖与手部，@图片2 只定碗和桌面。0–2 秒，右手食指贴住碗沿缺口。2–4 秒，手指与碗一起向右滑到桌缝。4–5 秒，食指抬起，碗停在桌缝。 |
| Wan 图生 | 右手食指抵住碗沿，碗底沿桌面向右滑动一掌宽。食指松开，碗停住，水面继续晃动。 |
| LTX 文生 | 顾寒用右手食指抵住粗瓷碗的缺口，把碗缓缓推向对面的空座。碗底在湿桌面留下一道窄痕。碗沿抵达桌缝时，手指松开。固定近景，油灯倒影随水纹晃动。 |

三种写法用于说明模型和输入模式差异，未经过真实生成比较。做单变量试验时只在同一模型和同一模式下更改正文，不同时更改参考、种子或参数。检查接触前、遮挡中、松手后三个时刻，实际问题消失才能记录为解决。

## 双片盲评

先保留同一镜号两次已追踪成功的原片，分别登记各自的 `--attempt` 和实际路径。两次必须为不同内容。不要用已经覆盖了旧片的同一文件建对照。

```powershell
$pair = python scripts/blind_review.py prepare 作品 --unit 第1集 --shot S01 --attempts 1 2 --json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$pair.page) { throw '盲评建档失败' }
$pair.page
```

打开命令返回的页面。新短剧从 `02_项目文档/`、新短片从 `02_项目/` 进入 `_eval/blind/public/<编号>/index.html`。旧工程已有根级 `_eval/` 时沿用原位。对照页里的匿名片段要保留，盲评会校验它们与原片的指纹。新旧稿分配到 A、B 两侧，尽量平衡整个项目中的位置。复用未投的同一组会保留原排序和原页面。新页面默认并排，窄屏可点“上下排列”。

1. 点“同时播放”看身份与动作，拖共同进度条可暂停两版并定位同一时刻。切慢速核对持物、视线、机位和切点。同步播放到较短片段末尾停止，较长片段可单独播放。默认静音，选“只听 A”或“只听 B”核对口型。
2. 选择 `A`、`B`、`tie`（平局）或 `both_bad`（都差），点“复制参数”。浏览器不允许自动复制时，手动复制已选中的文字。改选后须重新复制。页面不自动投票。
3. 项目操作者在 `python scripts/blind_review.py vote 作品` 后附上页面给出的 `--pair` 与 `--choice`，可再加 `--reviewer R01`。一组只记一票，匿名代号不承担身份验证。
4. 用 `python scripts/blind_review.py report 作品 --json` 汇总。待评对照不会展示版本对应关系。过期、损坏的票不入统计。

`groups.prompt_only` 要求种子已知且实际变量中仅正文改变。其余归入 `mixed`，包括完全相同输入的重抽。`newer_win_rate` 只使用明确选择了 A 或 B 的对照作分母，平局和都差分别列出。相同模型两稿互评应看 `by_model[].within_version` 的新旧稿偏好，不要用对称的候选条次胜率推断改稿效果。跨版本看 `cross_version`，同时更换正文、参考或参数时无法推断模型优劣。

公开对照文件夹保存两份复制的原片，另需相当于两片之和的空间。文件名和页面不显示镜号、模型和提示词，原片中的声音、水印、内嵌元数据、画面本身仍可能透露来源。浏览器需支持实际编码。页面联动不等于帧级同步。`private` 保存对应关系与投票，切勿提供给盲评者。能访问整个项目的操作者仍能查看映射。

## 正式审片和校准

盲评偏好和正式验收独立。即使更喜欢 A，也可能两片都不能用。请先看原片，写入实际检查维度、症状和结论，再查看模型建议。以下是已核对回执的使用示例。

```bash
python scripts/review_ledger.py mark 作品 --shot 第1集/S01 --attempt 1 --verdict fail --symptom F19 --checked F20 --note "松手时碗跟着手指抬起，反打方向正常"
python scripts/generation_trace.py show 作品 --unit 第1集 --shot S01 --attempt 1 --profile auto --json
python scripts/prompt_eval.py calibrate 作品 --json
python scripts/prompt_eval.py calibrate 作品 --holdout-unit 第2集 --json
```

`show --profile auto` 只采用该次最新相符的拒绝结论给出修复建议。`calibrate` 从正式账本实时生成只读样本索引，不复制视频，不使用合成标注或偏好投票冒充人工审片。

- `failures` 列出被拒镜号、次数、成片路径、内容指纹、症状、版本和漏报。`cases` 同时保留通过样本，供查看误报。不会输出原始提示词、审阅人和私有审片笔记。
- 不指定留出集时只报告 `observed`。调规则前先选独立集，可重复指定 `--holdout-unit`。整集所有版本同侧。任一指定集没有合格记录、开发组为空、规范化后的同稿跨组，均不发布指标。
- `by_split` 按组汇总，并按提供方、模型和版本分层。`pass_rate_reviewed` 只看有明确实审的生成次数。它不同于 `report` 的首轮可用率，不能拿未审或生成失败的样本当作实审通过。
- 只统计确认检查过的症状。F05、F07、F09、F10 有可检验的文字预警假设，F07 仅纳入走秀口径。其他维度只记录观察。分母不足显示 `null`。同镜重复生成并非独立试验，产品选择应同时看镜头数、审片覆盖和每可用秒成本。
- 历史原片不可复核时告警并排除。相同成片重复作为样本、当前成片不匹配、账本损坏或没有可核对的正式审片时，校准失败且不输出分组成绩。旧记录依然可通过 `report` 查看。

## 改词策略复核

**先选一个能核对的改动。** 如果[连续性检查](continuity-log.md#按分镜核对状态)发现上一镜左手、下一镜右手，先确认有无换手动作。按交接状态改下一镜开头可选 `F11.match`。如果持物手正确，但松手时碗仍粘着手指，改接触点与落点可选 `F19.contact`。只有遮挡后手指穿过碗沿时，才考虑 `F19.occlusion`。同一症状的不同改法分开记。

```bash
python scripts/prompt_eval.py catalog --symptom F19
python scripts/generation_trace.py show 作品 --unit 第1集 --shot S01 --attempt 1 --use-feedback
python scripts/generation_trace.py preview 作品 --input-spec 02_项目文档/_inputs/第1集/第二版.json --symptom F19 --use-feedback --json
```

**在重试时登记。** 下例假定第 1 次已追踪、有成功回执且正式审片确认 F19。保持提供方、模型、版本、模式、种子、负面词、参数和参考输入不变。先完成必要的生成授权，实际提交时登记本次方法。下列命令只在作品内记账，不发起生成。若为真实项目，把积分、产物、可用秒数和结论换成实测值。

```bash
python scripts/task_ledger.py submit 作品 --unit 第1集 --shot S01 --input-spec 02_项目文档/_inputs/第1集/第二版.json --strategy F19.contact
python scripts/task_ledger.py result 作品 --unit 第1集 --shot S01 --attempt 2 --status success --actual-credits 7 --artifact 07_分镜/第1集/视频段/S01_v002.mp4
python scripts/review_ledger.py mark 作品 --shot 第1集/S01 --attempt 2 --verdict pass --checked F19 --usable-seconds 4
python scripts/prompt_eval.py strategies 作品 --json
```

每次最多填一个目录编号。只改正文才有机会成为同条件对照，其他重试仍可照常记账。策略是提交人声明的修改意图，代码不会判断正文是否真的只改了一个语义变量。对照原稿可在受控环境中用 `prompt_eval.py report 作品 --show-diff`。原片逐版保留，覆盖文件会破坏可复核性。

**分开选择与复核。** 有独立集时，先指定留出集，再看候选。每次复评和预检都传相同的留出集，选择不会自动保存。省略时，`strategies` 把全部记录放进 `develop`，没有独立验证。预检默认 `general`，步态用 `--line walk`。回看历史时按该次最新正式拒绝记录确定症状和口径。

```bash
python scripts/prompt_eval.py strategies 作品 --holdout-unit 第2集 --json
python scripts/generation_trace.py preview 作品 --input-spec 02_项目文档/_inputs/第1集/第三版.json --symptom F19 --use-feedback --holdout-unit 第2集 --json
```

| 看哪里 | 怎么判断 |
|---|---|
| `summary` | `labelled` 是声明改法的重试，`unlabelled` 单列未标重试。`included` 是可比对照数，`excluded` 及 `exclusions` 说明缺口。账本异常时先看 `findings` |
| `comparisons` | 同一集同一镜的相邻两次都须有成功回执、可复核原片和正式拒绝或通过结论。前后都检查目标症状，旧片确有该症状。种子已知且仅正文有实质变化，模式已识别，F07 限 `walk`。`resolved` 只看目标症状消失，`effective` 还要求新版正式通过 |
| `strategies` | 按策略、提供方、模型、版本、模式、审片口径及分组统计。`added_credits` 累计已结算的新版费用。失败试验也保留。有效次数为零、存在排除或相关口径不明时，`credits_per_effective` 留空 |
| `candidate` | 仅在开发组有至少两个独立镜、至少两组原始输入、全部对照可比且有效、没有未明审片口径的相关重试、盲评未出现偏好旧版或两版均差时列为候选。未投票不计为胜出。单镜反复重试只提供观察 |
| `feedback.candidates` | 只带出当前症状、口径、提供方、模型、版本和模式相符的候选。`holdout` 原样列出同条件留出组，包括反例。值为 `null` 表示缺少独立对照。留出组不能参与选择，有反例时应回看原片再决定是否沿用 |

只有看到原片才能做正式判断。镜头按集号与镜号去重，`distinct_baselines` 按规范化旧稿和顺序一致的参考文件内容去重。换镜号、换种子或移动同一素材不能增加原始输入数。内容指纹能发现同一原片复用，无法排除内容相近的不同片段。全部结论只供本项目人工复核，不自动提交、改词或更新全局规则。

## 数据与退出码

`_eval/`、`_inputs/`、`.studio/`、`_continuity.json` 与任务、审片账本为作品私有数据，不随技能同步。不要把未经脱敏的项目或盲评私有映射公开。文档中的示例均不涉及实际提交平台或自动改稿。

`0` 表示命令完成，可能有建议。`1` 表示校验失败或校准证据不足。`2` 表示用法、输入或路径问题。盲评重复操作及回执不符会返回 `3`，不要重试投票。模型预检失败时，先核对参数与真实运行入口，不能只取输出指纹就开始生成。
