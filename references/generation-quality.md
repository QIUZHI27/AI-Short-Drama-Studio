# 提示词评测与生成输入追踪

想知道一句改写是否有用，先固定镜头、演员参考、参考顺序、模型版本、种子、时长和其他参数。两版都看过，再比较完成动作、持物、视线和切点。换图时同时改写台词，结果只能说明两版有差异。

## 目录

- [离线评测](#离线评测)
- [从镜头意图编译模型稿](#从镜头意图编译模型稿)
- [准备实际输入](#准备实际输入)
- [登记与回看](#登记与回看)
- [审片与复评](#审片与复评)
- [读懂统计](#读懂统计)
- [定位变化](#定位变化)

## 离线评测

在源码仓库中运行以下只读命令，无需密钥。安装包不附带 examples。

```bash
python scripts/prompt_eval.py run examples/prompt-craft/eval-cases.json --json
python scripts/generation_trace.py preview examples --input-spec prompt-craft/input.example.json --json
```

第一条将 20 组原稿与改稿交给实际的 `lint_prompt.diagnose`，逐稿比较 L00 至 L11。第二条读取四镜样例的第一镜和两份演示素材，仅核对结构和内容指纹。示例模型、参数和素材用于测试。

新增样本时使用以下结构。`expected` 须列出所有预期规则，确认没有才写空数组。衔接问题把 `text` 换成含两镜的 Markdown `table`，首镜提供上下文，第二镜接受检查。

```json
{
  "schema": 1,
  "source": "synthetic",
  "groups": [{
    "shot": "当铺/指印",
    "split": "develop",
    "line": "general",
    "before": {"text": "电影感，镜头推近。", "expected": ["L01", "L02"]},
    "after": {"text": "镜头从中景用两秒向前推进至特写，焦距不变。纸上露出半枚红指印。", "expected": []}
  }]
}
```

同一镜头的两版必须留在同一组。`develop` 用来改规则，`holdout` 留作回归，近似改写和同源内容应整组隔离。程序拒绝重复镜号、规范化后跨组重复的被测正文和缺失标签。规则指纹 `rules_sha256` 取自统一换行后的检查器源码。`missing` 是漏报，`unexpected` 是误报，任一标签不符就退出 1。留出组属于公开合成样本，不能据此宣称真实出片准确率。

## 从镜头意图编译模型稿

把镜头要发生的事放在意图文件里，把实际提供方、帧率、分辨率、种子、模型参数和参考职责放在目标文件里。目标沿用下一节的输入规格，去掉 `prompt`、`prompt_file`、`storyboard`、`compiled`。编译器使用本地模板重排已写明的事实。保留原句对白和素材顺序，不代替作者编剧情、翻译或调用平台。以下命令默认只预览，显式 `--include-content` 才展示完整生成规格。

```bash
python scripts/prompt_compiler.py compile examples/prompt-compiler --intent intent.zh.json --target seedance.json --unit 第1集 --shot 01 --include-content
python scripts/prompt_compiler.py compile examples/prompt-compiler --intent intent.zh.json --target wan.json --include-content
python scripts/prompt_compiler.py compile examples/prompt-compiler --intent intent.en.json --target ltx.json --include-content
```

意图须有 `version=1`、`language`、`subject`、`scene`、`camera` 和非空 `beats`。可补 `light` 与 `sound`。每拍必填 `action`，可补原句 `dialogue` 和可见末态 `end_state`。若指定秒数，所有拍均须有 `start` 和 `end`，从零开始、不重叠、无空档，结束时间不能超过目标帧数除以帧率。每个输入参考须说明 `purpose`，不要手填模型素材编号。

| 目标 | 编排与核对 |
|---|---|
| Seedance 2.0 和 2.5 | 文生先写人物和场景，动作、对白与末态归入同一拍。多素材按实际传入顺序分配图、视频、音频编号。首尾条件按已核对的模式绑定 |
| Wan2.1 | 文生先交代机位、空间和光线，再引入主体和动作。图生先写发生变化的动作。首尾帧按参考顺序包住中间过程，推荐中文。保留原扩写设置 |
| LTX-Video 0.9.8 | 以主动作开篇，将外观、场景、机位和后续动作合成英文单段。当前模板需要作者提供英文叙述，原句对白可保留其他语言。检查配置及条件媒体顺序 |

未识别的版本或模式、无法对应的参考、无效时间和模型硬错误会阻止编译。保留对白不代表平台会输出可用的声音。使用真实入口的参数，详见[版本与模式](evaluation-workflow.md#模型预检)。

指定 `--unit` 与 `--shot` 时，会先运行[连续性核对](continuity-log.md#按分镜核对状态)。中文稿带入首帧、动作和尾帧，剪辑说明和审片建议只作核对。英文稿须在意图的 `continuity` 中填写 `sha256` 以及对应的英文 `entry`、`exit` 和有变化时的 `events`。缺译稿会返回 PC03 及应核对的原账指纹。镜号保留前导零。

```bash
python scripts/prompt_compiler.py compile 作品 --intent 02_项目文档/_inputs/第1集/意图.json --target 02_项目文档/_inputs/目标.json --unit 第1集 --shot 01 --output 02_项目文档/_inputs/第1集/01-v1.json --json
python scripts/generation_trace.py preview 作品 --input-spec 02_项目文档/_inputs/第1集/01-v1.json --json
```

`--output` 只新建文件，不覆盖已有版本。`compiled.segments` 给出每段来源和 Unicode 字符区间，起点含、终点不含，连续覆盖正文。`spec_sha256` 对应编译结果，实际提交可用的 `input_sha256` 还包含规格路径及参考内容指纹。不要将两者混用。`generation_trace` 在预检和登记时重新编译，来源、模板、台账或正文不符时拒绝继续。已登记的历史版本仍可脱离现有源文件回看。`compiled` 自身变化不算平台生成参数变化。

出片后可按同一次成功回执做[实片技术与图文检查](media-qc.md)，逐镜看过以后再登记正式审片结论。

## 准备实际输入

示例中的 `作品` 是项目根目录，输入输出路径均相对于它。新短剧每镜规格放进 `02_项目文档/_inputs/第N集/`，全剧共用的工作流与目标配置只在上一级存一份。普通短片用 `02_项目/_inputs/`，省去集号。带货变体复用按[带货活动](commerce-campaign.md)保留在 `02_项目/commerce/`。回执已绑定的旧规格保留原路径。以下内容按实际平台、模型和源文件替换，不要传入原始请求头、带签名的下载链接或密钥。仅提交真实送出的最终正文。

在 `references` 中填写实际送入的文件路径。同一场景跨集复用时，逐镜引用同一个 `05_资产/场景/破败茶棚.png`。使用加工后的首帧或音轨时，引用分镜工作区中的相应版本。不要将原件另存到 `_inputs/`。下例采用[新作品分类目录](project-files.md)，已有作品和仓库样例按实际路径引用。

```json
{
  "version": 1,
  "provider": "local",
  "model": "demo",
  "model_version": "1.0",
  "prompt_file": "08_提示词/第1集/S01.txt",
  "negative_prompt": "",
  "seed": 42,
  "width": 960, "height": 544, "frames": 96, "fps": 24,
  "references": [
    {"role": "character", "path": "05_资产/角色/顾寒.png", "purpose": "固定发束、衣领和袖口"},
    {"role": "first_frame", "path": "07_分镜/第1集/首帧/段01/定稿.png", "purpose": "右手在碗左侧"},
    {"role": "last_frame", "path": "07_分镜/第1集/首帧/段02/定稿.png", "purpose": "食指停在缺口处，衔接下一段首帧"}
  ],
  "parameters": {"steps": 20, "guidance": 4.5},
  "workflow_file": "02_项目文档/_inputs/workflow.json"
}
```

- 正文来源三选一。`prompt` 直接放最终字符串，`prompt_file` 读 UTF-8 正文，`storyboard` 用 `{"path":"07_分镜/第1集/sb.json","shot":"1","field":"video_prompt"}` 指定镜号。默认读 `video_prompt`，也可指定 `prompt_text`。若平台实际输入另拼了全局风格、锁定句或台词，保存拼完的正文。直接内嵌原文无法感知外部稿件后来有无修改。
- 必填模型、模型版本、宽高、总帧数、帧率和种子。种子未知显式写 `null`，核对时提示 G06。`provider`、负向词、参考列表、额外参数和工作流可省略。平台特有的采样器、调度器、适配器版本及权重按实际值写进 `parameters`，不可把未知值猜成默认值。
- `references` 保持送入顺序。角色、场景、道具、风格、一般图片、首尾帧、参考视频、音频、动作和声音分别用 `character`、`scene`、`prop`、`style`、`image`、`first_frame`、`last_frame`、`video`、`audio`、`motion`、`voice`。首帧和尾帧各最多一个。素材与工作流仅保存路径和 SHA-256，须自行保留原文件。
- 完整指纹覆盖解析后的输入和来源。对象键顺序、JSON 缩进不影响它，数组顺序和正文空白会影响。清单原有的 12 位规范化提示词摘要继续用于旧版核对。已有 `input_freeze.py` 仍可用于分镜目录的生成前资产冻结。

## 登记与回看

以下 PowerShell 示例使用 `作品/02_项目文档/_inputs/第1集/S01.json`。先在本地预检。下列工具都不请求平台、不创建远程任务、不自动重试。估价、确认和实际提交沿用制作流程。确认实际送出的输入与预检一致后再登记，任务编号换成真实值。

```powershell
$preview = python scripts/generation_trace.py preview 作品 --input-spec 02_项目文档/_inputs/第1集/S01.json --json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$preview.input_sha256) { throw '预检失败' }
python scripts/task_ledger.py submit 作品 --unit 第1集 --shot S01 --input-spec 02_项目文档/_inputs/第1集/S01.json --expect-input-sha $preview.input_sha256 --job-id run-001 --request-id run-001-submit --json
```

登记时重新取指纹。若变动则退出 3 且不追加，不得把此状态当成远端请求失败。先到平台核对真实任务。`--job-id` 可省略，仅填平台的短编号。`--attempt` 采用本地登记返回的次数。下例按第一次成功、实际扣 6 分填写。

```bash
python scripts/task_ledger.py result 作品 --unit 第1集 --shot S01 --attempt 1 --status success --actual-credits 6 --artifact 07_分镜/第1集/视频段/S01.mp4 --request-id run-001-result --json
python scripts/generation_trace.py show 作品 --unit 第1集 --shot S01 --attempt 1 --json
python scripts/generation_trace.py verify 作品 --require-trace --json
```

失败或付费取消分别传 `--status failed` 或 `--status cancelled` 并填实耗。免费取消用 `cancel --attempt N`。同镜首次使用快照后，后续提交都要带规格。旧镜可以继续旧流程，也可以从下一次起追踪。不同尝试保留不同原片文件，已覆盖的旧片不能补审。`show` 回看历史时不依赖当前文件，省略次数取最新尝试。

**本地记账超时**。在发起登记前保存请求号。每个作品内一次写操作用一个 `--request-id`，上例的提交和结果分开编号。原命令重试沿用原号、参数和文件，返回 `replayed=true` 时以原序号为准。换镜头、改实耗、换规格或换原片时须重新核对。读不到原文件时先找回原件。请求号只保护本地登记，无法判断平台是否收到了生成请求。未核实平台状态前勿再次付费提交。

**强制重提后对账**。另举一例，若第 1 次仍在途就用 `--force` 登记了第 2 次，第 1 次会留在 `recover` 的 `superseded` 中。假设平台确认第 1 次已取消且扣了 0.5 分，可执行以下命令。未查实的费用不要填零。

```bash
python scripts/task_ledger.py recover 作品 --unit 第1集 --json
python scripts/task_ledger.py settle 作品 --unit 第1集 --shot S01 --attempt 1 --status cancelled --actual-credits 0.5 --request-id run-001-settle --json
python scripts/task_ledger.py report 作品 --json
```

`settle` 只核销被替换的旧尝试。即使平台报告成功，也只归入成功费用，旧片不会获得验收或取代当前选片。当前第 2 次仍要用 `result` 或 `cancel` 传 `--attempt 2`。尚未核销的次数单列在 `unsettled_superseded`。有未核销项时，总额只包含已知扣费。使用请求号或核销功能后，同一本账请统一使用支持它们的脚本，旧版可能忽略请求号或跳过核销行。

任务与审片账本及对应锁文件在同一目录。新短剧用 `02_项目文档/`，新短片用 `02_项目/`，旧账本按原位置续写。`_tasks.jsonl` 含私有正文和完整参数，`_review_ledger.jsonl` 含审阅笔记。不要对外发送这两个文件和 `_inputs/`。默认查看隐藏正文、负向词、用途和参数值，`show` 或 `preview` 显式传 `--include-content` 才会输出明文。筛查仅能识别常见凭证格式。项目仓库忽略这些路径，独立作品库需在自己的版本控制中保护它们。

## 审片与复评

先看完整片段，再看相邻切点。优先在不看文字预警的情况下审片，记录实际检查的项目。下列两条是不同结论的示例，第二条要求第 2 次回执真实存在且已看过。

```bash
python scripts/review_ledger.py mark 作品 --shot 第1集/S01 --attempt 1 --verdict fail --symptom F19 --checked F20 --note "第 2 秒食指碰到碗沿，碗却消失。反打视线方向正确。"
python scripts/review_ledger.py mark 作品 --shot 第1集/S01 --attempt 2 --verdict pass --checked F19 --checked F20 --usable-seconds 3.5
python scripts/review_ledger.py gate 作品
python scripts/prompt_eval.py report 作品 --json
```

`--symptom` 记录发现的症状，自动视为已检查。`--checked` 标注真正检查过的维度，两项均可重复。完整编码见 [提示词工艺](prompt-craft.md)。`fail` 必须写明问题，证据不足用 `provisional`。仅 `pass` 允许登记实际可用秒数，不能超过申报帧数对应时长，允许半帧舍入。可用 `--reviewer` 记录审阅人，走秀用 `--line walk`。

同次复审只取该次最后结论，旧片的通过不能替代最新片。文件路径由成功回执确定。若指定 `--file`，它必须与回执一致。登记时核对内容指纹，定稿门禁还会重新核对当前输入、清单和成片。命令只能证明有相符的记录，无法证明审阅者实际看过。

## 读懂统计

| 统计 | 分子与分母 |
|---|---|
| 审片覆盖率 | 有明确通过或拒绝结论的次数 / 成功生成次数 |
| 首轮可用率 | 第一次提交即审片通过的镜头 / 第一次已明确通过、拒绝或生成失败的镜头。待回执、取消、未审和暂定不入分母 |
| 重抽率 | 最新尝试编号大于 1 的镜头 / 有追踪的镜头。旧镜首次升级后仍保留已知重抽 |
| 每可用秒积分 | 已追踪尝试的成功、失败和取消实耗之和 / 每镜最新通过版本的实记可用秒数。仍有未结算、混合旧账、最新成功未审或通过片缺时长时返回 `null` |
| 症状统计 | 每种症状单列已检查和实际出现次数。没检查的维度不记为阴性。历史旧账和未绑定审阅单列，不填补未知事实 |

实际审片中的 F05 动作未完成、F07 脚底打滑、F09 机位不稳、F10 多运镜抖动分别与 L07、L05、L09/L10、L04 做探索性对照，F07 只用走秀样本。仅统计有明确判定且实际检查过该症状的记录。精确率为 TP/(TP+FP)，召回率为 TP/(TP+FN)，误报率为 FP/(FP+TN)，漏报率为 FN/(FN+TP)。分母为零显示 `null`。手部、轴线、接缝等缺少可靠单稿判据的维度只报告实审观察。

`revisions` 列出同一镜头相邻提交变更的字段和规则。症状变化只看两次都检查过的维度。只有已双审、评测口径一致、种子已知且仅正文改变，才标记 `prompt_only_pair`。加 `--show-diff` 可在本地查看具体文字差异。相同输入也可能生成不同结果，单组改善不能证明因果。

## 定位变化

反复改稿、按模型版本预检、同镜双片盲评与分组校准见[实片复评](evaluation-workflow.md)。默认输入预检也会检查模型规则，先确认命令成功再使用指纹。

`studio.py check` 在发现任务台账后核对逐镜最新输入。`verify --require-trace` 另外要求有任务且每个最新任务均有快照。它检查已登记任务的覆盖情况，无法发现从未登记的外部提交。

定稿时运行 `python scripts/studio.py check 作品 --require-review --json`，把 `review_ledger.py gate` 并入全量检查。也可单跑 `python scripts/review_ledger.py gate 作品 --json`。门禁按当前尝试核对实审记录、输入和原片。出现审片缺口时先补审，解决后重跑才能核完文件。若本轮发现账本、已读取的来源文件或产物变化，待写入结束后重新验收。即使加 `--incremental`，视觉验收也会重新执行。复刻按专用流程审整片和逐片。

| 标识 | 处理 |
|---|---|
| G01、Q01、Q02 | 账本损坏、状态冲突或审片无法对应回执。保留原件，核对提交序号和双方指纹 |
| G02、G03 | 找不到原始输入或字段已变。按镜号核查 `prompt`、`references[0].sha256`、`parameters.steps` 等字段，参考索引从 0 开始 |
| G04、G05、Q04 | 文件缺失、同名内容被换、重复回执路径、已有清单与任务冲突。核对原始产物与清单，避免直接覆盖旧证据 |
| G06、G07 | 种子未知或跟踪覆盖不足。核实平台记录，不能靠补填猜测值获得通过 |
| Q03、Q05 | 没有可评测的追踪、含未绑定旧记录或还有未审片段。统计成功不代表成片通过 |

变更检测针对本地登记的输入和现有文件。没有读取平台的隐藏参数，没有自动备份所有素材，也没有外部签名或不可篡改存储。
