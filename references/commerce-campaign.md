# 带货活动的单变量扩版与复盘

目标是回答“同一款、同一报价、同一套画面，只改一个地方会怎样”。一条短片仍可独立制作。需要对照时，在活动目录下准备已通过发布检查且已打包的 `A/`。每版都是独立的短视频工程，单独审核与发布授权。本流程不会调用付费生成、代替用户确认或向平台发片。

## 先准备 A，再排 B

下文在技能根运行，`活动` 替换为项目的父目录。基准包写在 `活动/A/06_发布/release.json`。旧工程沿用已有 `05_发布/`，包括历史包。如果一开始就计划比较两种开场，先把两种说法对应的证据登记到 A 商品卡，同一条主张的 `phrases` 中放核过的原话。不要为扩版临时添加未经核实的卖点。

```text
python scripts/commerce.py check 活动/A --stage release --json
python scripts/commerce.py init-campaign 活动 --dry-run --json
python scripts/commerce.py init-campaign 活动 --apply --json
```

最后一条在活动根独占创建 `campaign.json`。保留自动填入的 `base_release_sha256`，改好活动编号、实验类型、整组预算、候选内容。以下为要编辑的部分，不能整段覆盖生成的文件。

```json
{
  "campaign_id": "cup-test-01",
  "variable": "hook",
  "budget_credits": 0,
  "variants": [{"variant_id": "B", "value": "蓝色款，看这里"}],
  "authorized_sha256": "",
  "posts": []
}
```

| variable | value 的具体作用 | 保持不变的部分 |
|---|---|---|
| `hook` | 更新钩子和首镜字幕。首镜原有口播时同步改口播，可另填 `subtitle` 作为同一内容的短字幕 | 其他分镜、镜长、画面、包装、主张。原口播有变时清空主音轨绑定，录好后重新登记并审听 |
| `cover` | 更新脚本的封面文案 | 从开场到结尾的音画、发布文案、标签、评论 |
| `cta` | 更新脚本的评论区引导 | 整片和其他包装，片内口播保持不变 |

每个版本只填一项变化，编号兼作目录名，使用大写字母开头，可带大写字母、数字、下划线、短横线，最长 32 个字符。无口播首镜只改同一条钩子字幕。替换内容用单行纯文本，必须与该位置已绑定的完整主张或已核说法相符。要换 SKU、活动价或拍摄动作，另建活动。记录并固定人群、版位、投放方式和时长，预先约定主要指标、最低有意义差异和样本需求。

```text
python scripts/commerce.py variants 活动 --dry-run --json
python scripts/commerce.py variants 活动 --apply --json
```

1. 只读预览返回各版预期内容、整组积分和 `plan_sha256`。未填预算、超额或未获准时，保留全部方案但返回 `ok=false` 与阻塞原因，退出码为 1。预算只约束生成积分，人工、拍摄、配音及投放另计。未发起生成的全实拍项目可填 0。
2. 经用户确认整组方案后，把预览的 `plan_sha256` 原样填入 `campaign.json` 的 `authorized_sha256`，再执行第二条。这个值把批准绑定到本次输入和预算，无法证明批准人的身份，也不能作为授权外传、扣费或发布的依据。
3. 首次写入生成 `campaign-plan.json` 作为只读基线，候选工程先暂存并核对，再逐个改名到目标目录。如果中途停止，保持配置和 A 不变重跑。已落地且归属匹配的目录列入 `reused`，不覆盖人工改稿。归属不明或计划不一致时停止。已锁定计划要改实验时，保留旧活动，使用新的活动目录。
4. 检查 B 中的 `02_项目/commerce/variant.json`。若 `recording_required=true`，先录制新口播、核实授权，在 B 的商品卡登记音频并改 `plan.audio_master`。回听核对当前稿后，按脚本检查结果重新登记 `plan.audio_script_sha256`。不得继续用原口播充当另一个版本。只复制已登记且核过哈希的原件、画面稿和必要输入。没有继承审批、发布包、任务账本、密钥或旧质检报告。
5. 各版沿用单条工作流重新核对、渲染、审片、打包。任何一次发布都须单独授权。工程生成成功只表示已有独立草稿，仍需复核文字与实际画面。首尾动作、音轨与字幕的内容含义要由人判断。

**同一画面怎样避免重复计费。** 有生成镜时，A 必须有当前输入对应的已核验成功回执，采用的视频段放在 `04_分镜/视频段/`。将输入规格及其引用的工作流、提示词、原始意图和目标等独立文件放在 `02_项目/commerce/` 下，资料用 JSON 或 UTF-8 文本。B 通过 `reuse.json` 记录来源发布包、任务、来源镜号、输入指纹和片段指纹，并保存真实独立副本。核对不通过便停止，不能退回重新计费。预览中 `base_spent` 是 A 台账实耗，`additional_credits` 是本组额外生成成本。若 A 实耗 130 分且每版只借用相同片段，整组仍计 130 分。补录、重剪、审片等费用另记。

## 绑定真实发布结果

实际发布后，在 `campaign.json` 的 `posts` 追加每次发布的记录。例中的占位文字换成平台真实发布 ID、对应发布包的完整摘要及带时区的发布时间。一次发布只能绑定一个版本。仅复盘 A 时可直接填 `posts`，无需创建 B。

```json
[
  {
    "variant_id": "A",
    "post_id": "平台实际发布编号",
    "release_sha256": "从本次发布的 release.json 复制",
    "artifact_sha256": "从同一份 release.json 复制成片摘要",
    "published_at": "2026-12-18T09:00:00+08:00"
  }
]
```

发布时间需在打包之后，并落在有记录的投放窗口内，终点不含。报告从当前清单或 `06_发布/history/<release_sha256>.json` 找回当时版本，重算发布清单和实际成片文件指纹。核对获批脚本、画面稿、非音频商品素材、生成片段、报价快照与商品链接。仅改包装时渲染输入须保持一致，改片头时不得继续引用同一成片。旧报价今天已过期仍可回看当时表现。请保留历史成片，不能只留一行编号。核验能发现本地版本不符，无法在线证明真实平台挂车、受众分配或发布时间。

## 导入授权聚合 CSV

仅接收活动目录内的 UTF-8 CSV。每行是某次发布在一个观察窗口内的累计快照。使用以下完整表头，不附带买家姓名、电话、账号凭证或任意其他列。未知数值留空，明确为零才填 0，比例用 0 至 1 的小数，金额以币种主单位填非负十进制数。无报价时 `offer_id` 留空。

```csv
campaign_id,variant_id,artifact_sha256,platform,market,post_id,sku_id,offer_id,traffic_type,window_start,window_end,attribution,views,viewers,retention_definition,early_retention,completion_rate,avg_watch_seconds,product_impressions,product_clicks,click_users,paid_buyers,paid_orders,refund_orders,paid_gmv,refund_amount,ad_spend,currency,observed_at
```

```text
python scripts/commerce.py report 活动 --csv performance.csv --json
```

- `traffic_type` 分开填写自然与付费，例如 `organic`、`paid`。用 `attribution` 记录归因方式、期限及口径版本，用 `retention_definition` 记录平台留存定义，用 `currency` 记录三位大写币种代码。三个时间字段均用带时区的 ISO 8601 格式。
- 同平台、市场、发布 ID、SKU、流量类型、窗口和归因只保留 `observed_at` 最新快照。同一采集时刻的冲突值、同一窗口币种或口径变化会报错。各窗口单独看，24 小时和 72 小时不相加。
- 只在平台、市场、商品、报价、流量、币种、归因、留存定义、时区及相对发布的起止时间一致时配对。每组每版恰有一条且窗口已结束，才对已知指标列出相对 A 的差值。多个帖子、缺版、未到窗末均保留原始行待判断。
- `quality` 调用现有审片和提示词评测汇总，作用域是各版本**当前工程**的任务与审片记录。历史发布使用当时的成片和发布指纹。质量数据与经营数据分开展示，缺少生成记录时不当作质量达标。

| 输出 | 计算口径 |
|---|---|
| `ctr` | 商品卡点击次数 ÷ 商品卡曝光次数 |
| `buyer_rate` | 同一归因下的支付买家数 ÷ 点击人数 |
| `clicks_per_1000_views`、`orders_per_1000_clicks` | 每千次播放的商品点击次数、每千次商品点击的支付订单数 |
| `refund_rate`、`net_gmv` | 退款订单数 ÷ 支付订单数、支付金额减同口径退款金额。净成交额以十进制字符串保留金额 |
| `roas` | 同币种归因支付金额 ÷ 广告花费 |

缺分母、分母为零、窗口未结束或相应定义缺失时，相关结果为 `null`。报告只读，同一输入不会累计写入。差值仅用于复盘，所有 `winner` 均为空。退款未成熟要补导后续快照，自然流量不能代替随机分流，成交额也不能推断利润。
