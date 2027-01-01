# 单品带货脚本与证据

单条竖屏使用 `form=short` 和 `profile=commerce`。把每条公开说法连回同一规格的真实材料。一款一工程，脚本中出现的价格、规格、口播、字幕和包装都要有依据。仅有链接时先列待核问题，不编造资料或批准记录。

## 目录

- [建档与检查](#建档与检查)
- [商品与证据](#商品与证据)
- [脚本和画面稿](#脚本和画面稿)
- [镜头与声音](#镜头与声音)
- [报价](#报价)
- [核验边界](#核验边界)

## 建档与检查

从工作室技能根运行。以下用 A 表示用户指定的作品根目录。新工程先按[单品带货流程](commerce-video.md)用原话执行 `route`。缺路径时只请用户指定技能目录外的新路径或空目录。路径明确后用原话加 `--root` 路由，执行返回的 `prepare`，核对空目录建好后按 `guide` 给出实际投放路径。收到用户回应后，工作室按[作品文件管理](project-files.md)带 `--materials` 重跑 `prepare`。下例适用于 6 秒带货片，用户已回复“已放好”。

```text
python scripts/studio.py prepare A --form short --profile commerce --target 6 --materials ready --json
```

核对文件，补齐必要的 SKU、时长等信息，再完整执行本次返回的 `init` 参数数组建档。

已有带货工程按进度接续。已有独立目录的普通竖屏短片先用 `python scripts/commerce.py enable A --dry-run --json` 预览，确认启用后将 `--dry-run` 换为 `--apply`。工作室根据实际资料整理商品卡、镜头计划、脚本和画面稿，用户无需填写内部表格。空模板无法通过检查，补齐后运行以下两项检查。

```text
python scripts/commerce.py check A --stage script --json
python scripts/studio.py check A --json
```

单独的 `--stage script` 只验资料与文字，不能代表实拍、渲染或批准完成。

## 商品与证据

业务 JSON 放在 `02_项目/commerce/`，均使用 UTF-8、唯一键及整数 `schema_version=1`。直接引用 `01_资产/` 分类子目录中的原件，用相对工程根目录的路径和正斜线。同一素材只登记一次，多镜复用同一个 `asset_id`。整个资产库内的图片主名须唯一，包括凭证截图、分镜图和品牌图。同款多视角分开命名。下例用空摘要和未核状态展示填法，替换为真实证据后才可使用。

```json
{
  "schema_version": 1,
  "product_id": "CUP", "shop_id": "shop", "sku_id": "BLUE-500",
  "platform": "抖音", "market": "CN", "url": "https://example.org/CUP/BLUE-500",
  "color": "蓝色", "quantity": 1, "spec": "500 mL",
  "assets": [
    {"asset_id":"front","role":"image","path":"01_资产/商品原图/front.png","sku_id":"BLUE-500","sha256":"","rights":"","rights_until":""},
    {"asset_id":"spec","role":"document","path":"01_资产/规格证明/spec.txt","sku_id":"BLUE-500","sha256":"","rights":"","rights_until":""}
  ],
  "claims": [
    {"claim_id":"C1","kind":"appearance","text":"蓝色杯身","phrases":["先看蓝色杯身","蓝色杯子","#蓝色水杯","喜欢蓝色吗？"],"asset_id":"front","locator":"杯身正面","verified":false},
    {"claim_id":"C2","kind":"spec","text":"蓝色 500 mL","phrases":["蓝色五百毫升"],"asset_id":"spec","locator":"规格第 1 行","verified":false}
  ]
}
```

- `product.json` 锁定店铺、商品、市场、平台和完整 SKU。用真实 HTTPS 商品链接，勿填令牌、私有签名地址或只有价格区间的页面。数量为正整数。商品后台、页面选项、实物标签须人工对齐。
- 每个 `asset_id` 对应一个非空独立文件，拒绝越界、链接和重复引用同一路径。用 `Get-FileHash -Algorithm SHA256 -LiteralPath 'A/01_资产/商品原图/front.png'` 获取文件摘要，填入 64 位小写十六进制。`rights` 写授权范围及凭证编号，`rights_until` 用带时区的时间，例如 `2027-03-01T00:00:00+08:00`。到期瞬间即不可用。所有声明的素材都要覆盖计划展示窗口。
- 原图 `image` 可支持外观。实拍 `capture` 支持操作过程。说明书或检测报告用 `document`，配音用 `audio`，报价快照用 `offer`，风格参照用 `style`。后三种不可作为商品性能证据。不能用静图证明操作、保温或防水。
- 每个 `claim_id` 写一条已核事实。`kind` 可选 `appearance`、`spec`、`operation`、`performance` 或普通 `fact`。`locator` 指明页、行、实拍帧或图片区域。核对后把 `verified` 设为布尔 `true`。`phrases` 存放这项事实可用的完整表达，包括问句、引导语和备选开场。每条表达都要逐句审核。与事实无关的引导语只放在相关商品条目，勿借此加入未证实的功能。

## 脚本和画面稿

先核对 `01_资产/脚本资料/` 中的原稿、字幕和 `01_资产/已有分镜/` 中的镜头方案。保留原件，按确认的资料编排工作稿和 `04_分镜/sb.json`。核对 `品牌素材/` 与 `授权凭证/` 时，分别确认使用规范和许可范围。不能仅靠品牌图、分镜示意图或风格样片证明商品性能。

`03_脚本/脚本.md` 中用同一个表管理正式的口播和字幕，表外不另存一份口播稿。下面为无声图文短片，镜头各 3 秒。镜头之间无断档或重叠，单镜至少 1.5 秒，最后一镜结束时刻须等于 `target_seconds`。

```markdown
# 蓝色杯身与容量
## 钩子
先看蓝色杯身
## 场景 1
桌面。
## 分镜
| 时间 | 镜号 | 画面 | 口播 | 字幕 | 主张 |
|---|---|---|---|---|---|
| 0-3s | 01 | 近景，@front 蓝色杯身朝向镜头，左窗柔光。 | | 先看蓝色杯身 | C1 |
| 3-6s | 02 | 中景，@front 蓝色水杯直立于桌面，侧光。 | | 蓝色 500 mL | C2 |
## 封面文案
蓝色杯子
## 发布文案
蓝色 500 mL
## 话题标签
#蓝色水杯
## 评论区引导
喜欢蓝色吗？
```

钩子与首镜口播或字幕开头一致。主张列用逗号连接多个编号，无文案的空镜可留空。用完整句号、问号或叹号分句。除末尾中文句号可省略外，建议逐字复用已核原话。话题一行可含多个标签，整行登记。不要用多余标题或表格备注充当要发布的正文。

在 `04_分镜/sb.json` 写同序同号画面稿。每个 `prompt_text` 对应脚本画面列，可尾附“无时间码，无字幕。”，保留实物自带包装文字。数字镜号也写成字符串，保留前导零。

```json
{"shots":[
  {"shot_number":"01","scene_id":"S1","prompt_text":"近景，@front 蓝色杯身朝向镜头，左窗柔光。无时间码，无字幕。"},
  {"shot_number":"02","scene_id":"S1","prompt_text":"中景，@front 蓝色水杯直立于桌面，侧光。无时间码，无字幕。"}
]}
```

## 镜头与声音

`plan.json` 使用同一序列的镜号。脚本时间是成片时间，实拍帧是原视频位置。

```json
{
  "schema_version": 1, "sku_id": "BLUE-500", "audio_master": null,
  "bindings": [
    {"unit":"本片","shot_number":"01","purpose":"外观","source":"image","asset_id":"front","claim_ids":["C1"]},
    {"unit":"本片","shot_number":"02","purpose":"选款","source":"image","asset_id":"front","claim_ids":["C2"]}
  ],
  "packaging_claims":{"cover":["C1"],"copy":["C2"],"tags":["C1"],"comment":["C1"]},
  "generation_jobs":[], "offer_shots":[]
}
```

- 四个包装字段依次对应封面、发布文案、话题和评论。每项用自己的主张列表，不能跨字段挪用。
- 实拍镜的 `source` 为 `capture`，给出同名角色的 `asset_id` 及整数帧 `start_frame`、`end_frame`，含起不含止。多镜证明同一次操作，引用同一 `kind=operation` 事实和同一个 `proof_group`，相邻区间无缺帧、无重叠。剪辑单阶段复核原片区间。
- 生成镜的 `source` 为 `generated`，填写 `job_id`，不手填回执资产。`generation_jobs` 每个任务仅登记一次，`shot_number` 指向使用它的一镜。生成前另验模型、报价、规格、素材授权与回执。生成画面不可充当实拍证明。
- `audio_master` 选授权的 `audio` 或带声 `capture` 素材编号。静音填 `null` 并清空口播列。尚未录音的脚本可以先保留口播，但剪辑前须实测主音轨时长。口播用“五百毫升”，字幕可用“500 mL”。中文写全数字可避免漏算时长。

## 报价

不说价时不建 `offer.json`，`offer_shots` 留空，绑定中不写 `price_text`。说价时补录 `role=offer` 的后台快照，填写以下三处关系。

1. `offer.json` 提供 `schema_version`、`offer_id`、`sku_id`、`shop_id`、`market`、`url`、`currency`、`price_minor`、`conditions`、`valid_from`、`valid_until`、`checked_at` 与快照 `asset_id`。仓内首版支持 CNY 正整数分，金额小于十万元。额外填写商品、平台、颜色、规格或数量时必须与商品卡一致。
2. `plan.json` 的 `window_start` 和 `window_end` 指计划展示窗口，所有时间带时区，开始包含、结束不含。报价须已复核、当前生效、覆盖整个窗口。无可靠下架机制时优先不说时效价。
3. 在 `offer_shots` 列出所有报价镜号，在对应绑定填写准确的 `price_text`。例如 `price_minor=1990`，无门槛时 `conditions` 填“无”，显示“19.90元”，口播独立成句“十九元九角。”。门槛为“满两件”时，显示“19.90元（满两件）”，口播独立成句“十九元九角，满两件。”。口播若有条件，条件也写中文读法。价格单独叠加，避免重复写入字幕或底片。封面、发布文案、标签与评论不放时效价。

## 核验边界

脚本检查能发现文件变化、授权到期、缺主张、未登记说法、常见颜色及数量规格矛盾、报价窗口和门槛不符。声明的原文、授权依据、链接真实落点、证据内容与实物一致性仍需人核。检查不访问商品页、不听写原声、不判定隐含功效。空模板、单独的脚本、通过某一项检查都不能替代真实商品和成片审核。
