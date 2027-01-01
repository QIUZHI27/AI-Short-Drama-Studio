# 单品带货短视频

每条短片使用一个店铺、一款 SKU、一套 9∶16 画面，时长不超过 60 秒。默认中文，报价支持人民币。无需平台登录。任务登记、素材外传授权、审片和对外发布授权彼此独立，所有命令均在本地执行。

## 目录

- [新建时先收素材](#新建时先收素材)
- [一次准备好什么](#一次准备好什么)
- [建档和脚本](#建档和脚本)
- [生成任务和费用](#生成任务和费用)
- [剪辑、复核和内部发布包](#剪辑复核和内部发布包)
- [变更与复盘](#变更与复盘)

## 新建时先收素材

1. 从技能根只读运行 `python scripts/studio.py route "用户原话"`。缺路径时先只请用户指定本条作品的根文件夹（技能目录外的新路径或空目录）。多版先请用户指定基准片 A 的作品根，不能擅自在所给路径下再套一层 `A/`。路径已给或上下文已明确时不重复问，直接用原话加 `--root "作品目录"` 路由。已有工程按下方接续或启用，复刻仍走七步流程。
2. 新作品执行路由返回的 `prepare` 参数数组。例如 `python scripts/studio.py prepare 活动/A --form short --profile commerce --target 15 --json`。命令中的 `活动/A` 请替换为用户指定的完整作品路径。只建空文件夹，核对创建结果后再按 `guide` 给出实际投放路径，详见[作品文件管理](project-files.md)。
3. 请用户将原件按用途放入 `01_资产/` 下的子目录。每份只放一次，未用的类别可留空。
   - 商品照片放 `商品原图/`，演示或直播原片放 `实拍视频/`。
   - 参数页和检测材料放 `规格证明/`，价格及活动截图放 `报价凭证/`，使用许可放 `授权凭证/`。
   - 标识、品牌色、字体和包装规范放 `品牌素材/`，样片放 `风格参考/`，录音和配乐放 `音频/`。
   - 需求、文案和已有字幕放 `脚本资料/`，镜头表、分镜图及动态分镜放 `已有分镜/`。
4. 提示用户“放好后回复‘已放好’，也可以说‘暂无素材’或指定只用已给的内容。”收到回应后，工作室分别加 `--materials ready`、`--materials none` 或 `--materials provided` 重跑 `prepare`，核对各类数量和实际文件，按下表只补问必要且仍缺的信息，如 SKU、时长。再按返回的 `init` 参数数组建档。工作室根据原件整理内部表格，用户无需填写 JSON。

## 一次准备好什么

| 资料 | 最少要知道什么 | 不足时的交付 |
|---|---|---|
| 商品卡和页面 | 店铺、市场、商品和 SKU、颜色、规格、件数、实际链接 | 给选题与待核问题，暂不承诺型号、功效或价格 |
| 证据和授权 | 原图或实拍、规格资料、说法在原件中的位置、使用范围与期限。检查商标、肖像、声音、音乐和转授权 | 列出缺拍镜头、所需角度、动作起止、待核规格。参考图只作风格参考 |
| 促销 | 后台快照、限定条件、含时区的有效期和展示窗口 | 省略报价。旧价已进入实拍、贴字或原声时需重剪或重录 |
| 创意和目标 | 开场要回答的问题、画面能证明的一个动作、选款或购买引导 | 单条先做基准稿。多条保留数量，先审 A 再扩版 |

单品演示要看清操作前后。服饰先锁颜色与尺码，保留站定、走动和转身。回放剪辑保留完整问题、回答和条件，核实切换商品的时刻。人物剧情不虚构体验。涉及换人或按原片复刻时沿用复刻流程，不能通过带货模式绕过切点、映射、两次接缝和人工审核。

## 建档和脚本

以下以用户指定的 `活动/A` 为作品根，单条可用任意作品名。若用户已回复“已放好”，对上文的 15 秒新片运行投放核对。

```text
python scripts/studio.py prepare 活动/A --form short --profile commerce --target 15 --materials ready --json
```

按[作品文件管理](project-files.md)核实资料、使用范围和必要信息，完整执行本次返回的 `init` 参数数组。缺少可核查的商品证据时，按上表限制本次交付范围。

已有带货工程按进度接续。已有普通竖屏短片先执行 `python scripts/commerce.py enable 活动/A --dry-run --json`，确认转入带货模式后改为 `--apply`。仅支持 schema 3 的独立目录单条工程，先将原 studio.json 备份到 `02_项目/history/`，已有脚本和资料保留。旧布局可继续走原流程，启用前另按工作室迁移说明操作。回退应恢复整份工程备份，并保留当前证据与台账副本。不能单删 profile 规避校验。

工作室按[商品与脚本样例](commerce-script.md)填写 `02_项目/commerce/` 的 product.json、plan.json 和按需建立的 offer.json。直接引用已投放的原件，根据实际文件获取摘要，例如 `Get-FileHash -Algorithm SHA256 -LiteralPath '活动/A/01_资产/商品原图/front.png'`，将十六进制结果转成小写。脚本在 `03_脚本/脚本.md`，画面稿在 `04_分镜/sb.json`，镜号须逐一对应。整理后运行检查。

```text
python scripts/commerce.py check 活动/A --stage script --json
python scripts/studio.py status 活动/A --json
python scripts/studio.py board 活动/A
```

`script` 阶段只查稿件与证据，失败时看 findings 和可判断的 missing，成功时可交脚本、画面稿、evidence 证据表、packaging 四项包装及待补音画。若只写稿，到此停止。实际画面、口播能否支持声明仍由人判断。

## 生成任务和费用

实拍、原图不登记生成任务。生成镜沿用[模型编译与生成追踪](generation-quality.md)，用生成规格 JSON 保存实际输入。外部服务必须填写 provider。以下示例是计划中的一项，未获得任何授权。

```json
{
  "budget_credits": 150,
  "generation_jobs": [
    {"job_id":"J1","shot_number":"01","input_spec":"02_项目/commerce/task.json",
     "model":"seedance-2.5","duration":5,"res":"720p","external":true}
  ]
}
```

每个任务绑定至少一镜，使用 `source=generated` 和对应 job_id，去掉 asset_id。多镜共用一次生成时按帧取段。规格文件可引用工程内已授权资产，示例如下。按实际服务填写 provider 和模型参数，核对最终提示词与画面稿，避免把活动价画进底片。

```json
{
  "model":"seedance-2.5","model_version":"2.5","provider":"jimeng","seed":3,
  "frames":120,"fps":24,"width":720,"height":1280,"prompt":"蓝色杯身保持正面，左窗柔光。",
  "references":[{"role":"prop","path":"01_资产/商品原图/front.png"}]
}
```

```text
python scripts/estimate_cost.py 活动/A --json
python scripts/commerce.py check 活动/A --stage generate --json
```

使用工程目录估价，避免按单个 sb.json 的全部镜头计算。未知价格需在任务上注明非负整数 quoted_credits 和 quote_source。核对服务商界面和可用额度，内置价只作估算。预算至少覆盖已扣、在途和计划提交，total 另含建议重试余量。失败后也按实际扣费重算。付费须确认 budget，外部任务须另确认 transfer。按下节逐项登记后重新检查，通过才能提交。

实际提交前复核本次输入、报价与授权。台账命令只记账，不调用模型。按真实发送版本和返回的尝试号登记，参数示例如下。出现超时先用 recover 对账，勿重复送出。

```text
python scripts/task_ledger.py submit 活动/A --unit 本片 --shot 01 --job-id J1 --input-spec 02_项目/commerce/task.json --expect-input-sha 实际输入摘要 --request-id J1-submit-1 --json
python scripts/task_ledger.py result 活动/A --unit 本片 --shot 01 --attempt 1 --status success --artifact 04_分镜/视频段/J1.mp4 --actual-credits 130 --request-id J1-result-1 --json
```

`--job-id` 对应计划任务，`--request-id` 对应一笔本地登记。重放只返回原回执和原报价，不能作为新一轮付费或外传的授权。若 `recover` 列出被替换的旧任务，先按平台实耗[逐笔核销](generation-quality.md#登记与回看)。核验时若计划、任务、审批或已读素材变化，重新检查当前版本。只有本次 `ok=true` 的结果可用于下一步，最终发布还要核对 `publication_authorized`。

## 剪辑、复核和内部发布包

1. 口播需完整主音轨，按 `check --stage script` 的 spoken 时间与原文回听。确认无误再把返回的 audio_script_sha256 登记到 plan.json。轨道、台词、报价读法或时间变化时重核。音轨不匹配须重录，不能仅更新摘要。成片音轨的 active_seconds 只记录每个口播镜内的非静音秒数，声音可能来自环境或音乐。
2. 按[剪辑说明](commerce-media.md)执行 edit、render 预览、render --apply。实际合成需要带 CUDA、scale_cuda、libass、h264_nvenc 的 FFmpeg 和 ffprobe，另需支持字幕的字体。未配备该环境时仍能写稿、估价、准备审片和复盘。
3. 打开命令返回的 review 页面，逐镜核对商品原图、主张证据、实拍范围、字幕和操作，播放整片核对声音、节奏、接缝及商品一致性。可按[实片质检](media-qc.md)先执行 `media_qc.py inspect` 并加 `--save`，将报告编号登记到 plan 的 `media_reports` 对象，以镜号或 `final` 为键。已登记报告必须与采用文件匹配，技术结论不能代替人工审片。
4. 在 plan.json 的 disclosure 分别填写 ad 和 ai，取值 mark 或 not_applicable，basis 写实际核验依据。使用生成镜必须将 ai 设为 mark。核实当前平台和市场要求，确认成片与实际发布操作中的标识。
5. 在 plan.json 以 cover_frame 选择从零开始的成片帧号，默认首帧。也可改用 cover_asset_id 指定已授权商品图，二选一。发布包保存所选帧的位置或图片路径及摘要、独立封面文案，不烘焙平台封面字。核对画面和文案后再交付。
6. 运行 `python scripts/commerce.py check 活动/A --stage release --json`，逐项获取待审范围。product 核对商品、封面、挂车链接、实际规格和证据，segments 核对逐段，whole 核对整片，disclosure 核对披露。每项须确有对应人员的决定，不能根据命令成功自动批准。

以下用 whole 举例。先预览，向审核人展示对应文件与版本，确认后填入预览返回的完整 sha256、实际审核人和具体依据。拒绝用 reject。其他范围遵循同一流程。

```text
python scripts/commerce.py review 活动/A --scope whole --dry-run --json
python scripts/commerce.py review 活动/A --scope whole --decision approve --by 审核人 --reason 核验依据 --expect-sha 完整摘要 --apply --json
python scripts/commerce.py package 活动/A --dry-run --json
python scripts/commerce.py package 活动/A --apply --json
python scripts/commerce.py check 活动/A --stage release --json
```

仅交付 release 检查确认的 `06_发布/release.json`、它指定的成片和核准包装。旧工程沿用已有 `05_发布/`。新版打包时，工作室将核准主片移动至 `05_最终成片/`，同步更新当前清单和双轨审核页。工程、审核和交付共用这一份 MP4，勿再手动复制。历史包存放在发布目录的 history 下。执行 `python scripts/studio.py check 活动/A --require-review --json` 可复核时段、整片、商品和披露决定。全实拍作品按成片帧区间核对，无需补造独立片段或生成任务。

内部审片页、原始证据、审批记录和密钥目录均不对外发送。需要外发时另核实目标账号、时间、报价、权益和商品页，登记对应发布包的 publish 决定。发布包变更须重新授权。所有登记都基于本地文件和人工身份记录，不验证现实身份，也不代为发布。

## 变更与复盘

`check` 返回 ready、review、blocked 或 stale。退出 0 仅表示所选阶段通过。未通过退出 1，参数错误退出 2。`studio.py check` 自动选择阶段，带货判断每次重算。最终交付需显式检查 release。脚本完成、成片存在、内部发布包就绪、已获外发许可分别显示。

改封面不动视频审核，改尾卡重新合成但复用未变的生成输入。口播含价需同步改录。改证据、授权、规格或链接要重查所有受影响声明。见[独立扩版和 CSV 复盘](commerce-campaign.md)。按实际发布 ID 绑定当时的版本，保留分母、时间窗口、自然或付费来源和归因口径。指标缺失时不代填，不把审片表现推断为成交结果。
