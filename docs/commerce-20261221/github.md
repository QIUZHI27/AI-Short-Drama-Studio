# 电商带货视频 GitHub 证据表

[回到实施方案](README.md) · 2026-12-21 快照 · 42 个公开仓库

**最值得组合的三段**是 Scene Machine 的商品与图片配对、codex-tiktok-video-factory 的逐句证据和基准片审核、Product Video Ads 的可更新报价层。三者分别解决拍错款、说错卖点和调价要重拍的问题。ClipForge 可用来对照全流程，首版不引入其运行时。

## 样本与证据强度

- 通过 GitHub 仓库检索、GitHub API 与网页搜索交叉发现候选。检索词覆盖“带货 视频”“带货剪辑”“电商视频”“商品图 生成”“product video ads”“ecommerce video generation”“UGC ads”“product fidelity”“shoppable video”等。按实际环节补查平台 SDK、配音转写和上游许可证。去掉镜像、仅列工具的网址站、无关商城和纯下载包。此表是目的抽样，无法代表 GitHub 全量排名。
- 每行固定到默认分支当次提交，日期取该提交的 UTC committer 时间，星标数取自本次查询。42 项均未标记归档。部分仓库搜索请求遇到连接中断，用其他关键词和仓库直查补充。未把查询失败当作无项目。
- **源码、测试、SDK**表示看过具体实现或断言。**模板、提示词、技能、说明、许可**表示只据相应材料得出该行结论。表格分别给出观察和建议。没有安装这些项目、提交用户数据、运行模型或购买 API。维护信号只辅助评估，近期推送或高星不能证明可用性。
- 许可先读 GitHub 识别结果，遇到不明确、商用限制或模型依赖再看声明。[Atlas](https://github.com/AtlasCloudAI/atlas-marketing-studio/blob/18ec178052f6f97612813997613d88ce34b02fc5/README.md#L174-L176)、[one-daihuo](https://github.com/AKA-liang/one-daihuo/blob/7990fd637f1b5095404bf5ac5f5e4c738a413304/README.md#L298-L300) 在 README 标 MIT，所查树未找到独立许可证，API 也未识别。[DramaClaw](https://github.com/dramaclaw/dramaclaw/blob/6a45d771e974fff38ff758f4bf221f7ee9932cbb/README.md#L382-L388) 要逐目录辨别。表中“未识别”不代表授权。建议 MIT 主仓先用公开思路和独立实现，拟移植时按具体文件核许可、版权声明、NOTICE 及修改说明。权重、训练数据、声音、音乐、字体、平台和接口条款另查。这里未作商业授权担保。

## 关键取舍的源码证据

### 1. 同一款的价格、规格和画面要一起核验

[ClipForge 商品解析](https://github.com/xixihhhh/clipforge/blob/5f4634c25bc097bc01661362fd6e22582a79efa5/src/lib/product-ingest.ts#L130-L133)先选第一条报价，再回退到价格区间端点。[另一套比对器](https://github.com/JuneYaooo/self-media-compliance-review/blob/adadcaf197496a4ad5b5fdc056a0ce36cbafc1f6/tools/compare_product_link.py#L197-L244)分字段收集规格值，对价格取集合交集。若 A 为蓝色 350 mL 19 元，B 为白色 500 mL 29 元，单项均存在，组合“蓝色 500 mL 19 元”仍不存在。这是从源码构造的反例。

先按店铺、市场、商品和 SKU 取唯一一行，再核同一行全部字段。[Scene Machine 的错误配对测试](https://github.com/google-marketing-solutions/scene-machine/blob/917a406390230b33aa2879699fe43c4eb7e0bf0d/actions/test/test_write_products_script.py#L80-L146)示范了重试与终止。将关系扩展到素材版本和证据。相似度高但身份不明的镜头只进候选区。

### 2. 有证据字段，还需要查覆盖和出处

[HiAPIAI 分镜模板](https://github.com/HiAPIAI/awesome-ai-video-workflows/blob/f4a2a7e720e49248f6680c1c3f44cd22cb79ffb3/templates/shot-plan.example.json)适合记录首尾状态。它的[仓库校验](https://github.com/HiAPIAI/awesome-ai-video-workflows/blob/f4a2a7e720e49248f6680c1c3f44cd22cb79ffb3/scripts/validate-repository.mjs#L86-L117)不能替代商品声明审查。[剪辑计划](https://github.com/yongyingZou/codex-tiktok-video-factory/blob/37ad357081e390248d93ff6a2c8898eb106be7c3/examples/edit-plan.example.json)已将购买理由、画面与口播建立联系，[证据类别检查](https://github.com/yongyingZou/codex-tiktok-video-factory/blob/37ad357081e390248d93ff6a2c8898eb106be7c3/plugins/codex-tiktok-video-factory/skills/tk-product-video-factory/scripts/pipeline.py#L1118-L1126)允许重复来源。二次转述和多次出现都不能独立证明性能。新增规则应逐句追溯到商家原始材料，检查未标注的数字、承诺、封面和评论引导。

### 3. 商品镜、声音和计费有三种不同粒度

[单独保存商品原图](https://github.com/nutllwhy/ai-selling-video/blob/9bd00d3784a4ce8fb2da8a5049ce8d8b2d290052/ai-selling-video/SKILL.md#L30-L34)能降低把上一次生成错图继续当基准的风险。[合成脚本](https://github.com/xianyu110/ecommerce-video-skills/blob/9c5363ea354c720d88762832763d94554c2afece/scripts/assemble.py#L101-L118)转码时去原声并选 libx264，[最终混音](https://github.com/xianyu110/ecommerce-video-skills/blob/9c5363ea354c720d88762832763d94554c2afece/scripts/assemble.py#L263-L269)主要来自 TTS 和 BGM，[Edge 配音](https://github.com/xianyu110/ecommerce-video-skills/blob/9c5363ea354c720d88762832763d94554c2afece/scripts/tts_edge.py#L22-L50)有在线依赖。[AgentKit 的工具注册](https://github.com/bytedance/agentkit-samples/blob/fa710a6692463993df80f2c57d3444914b369ffe/python/02-use-cases/ad_video_gen/agent.py#L19-L47)与[四格提示词](https://github.com/bytedance/agentkit-samples/blob/fa710a6692463993df80f2c57d3444914b369ffe/python/02-use-cases/ad_video_gen/prompt.py#L17-L38)表明，多格可对应一次生成。结论是单独维护画面剪辑表、主音轨和生成任务清单。

### 4. 质检要能识别缺失与损坏

[ClipForge 评审响应解析](https://github.com/xixihhhh/clipforge/blob/5f4634c25bc097bc01661362fd6e22582a79efa5/mcp/clipforge-mcp.mjs#L2246-L2289)在特定无效 JSON 或未知缺陷码下可能得到空缺陷列表，并进入通过分支。[素材来源判断](https://github.com/xixihhhh/clipforge/blob/5f4634c25bc097bc01661362fd6e22582a79efa5/src/lib/asset-credits.ts#L102-L125)对上传、本地或商品图可直接给低风险。建议把“回执损坏”“未经授权的本地图”“评审结果没有对应画面”作为失败样本。[UGC 结果字段校验](https://github.com/JimmyJiang967/ugc-product-video-skill/blob/a413eaa2d83a1285c1bef2353d80304e914c4b17/ugc-product-video/scripts/validate_ugc_result.py#L104-L120)也不能单独证明成片听写完成。

### 5. 适配成本与实验可信度

[ClipForge 的 MCP 接口](https://github.com/xixihhhh/clipforge/blob/5f4634c25bc097bc01661362fd6e22582a79efa5/mcp/README.md#L9-L17)依赖服务实例和 Node 环境。[镜头清单](https://github.com/xixihhhh/clipforge/blob/5f4634c25bc097bc01661362fd6e22582a79efa5/src/lib/shot-manifest.ts#L427-L432)限制来源工具，本仓不能冒充兼容。若后续确需并行工作台，先用独立测试工程验证支持的接口、许可证和导回格式。[默认裁剪策略](https://github.com/xixihhhh/clipforge/blob/5f4634c25bc097bc01661362fd6e22582a79efa5/src/lib/variant-matrix.ts#L433-L443)可能破坏成对实验，[风格排名](https://github.com/xixihhhh/clipforge/blob/5f4634c25bc097bc01661362fd6e22582a79efa5/src/lib/performance-insights.ts#L60-L95)以订单除播放排序，两条样本即可加入推荐。首期保留原始计数、归因窗口、投流与缺失值，只输出描述性结论。

### 6. 维护信号怎样读

本次抽查提交对应的 Actions。[跨平台测试](https://github.com/yongyingZou/codex-tiktok-video-factory/actions/runs/32222829159)、[ClipForge CI](https://github.com/xixihhhh/clipforge/actions/runs/50242491153)、[模板仓测试](https://github.com/HiAPIAI/awesome-ai-video-workflows/actions/runs/50084878050)均显示成功。[静态站点部署](https://github.com/xianyu110/ecommerce-video-skills/actions/runs/47737896759)和[提交前检查](https://github.com/bytedance/agentkit-samples/actions/runs/50268098560)的成功仅覆盖对应任务。Scene Machine 有具体失败路径测试，另见[依赖更新失败记录](https://github.com/google-marketing-solutions/scene-machine/actions/runs/50077391800)，两类证据分开看。未审全量历史，也未据此判断线上成片质量。

## 项目清单

### 优先精读的十个项目

| 序号 | 项目与固定证据 | 默认分支提交日 · 星标 | 许可线索 | 所查路径的行为 | 本仓取舍 |
|---|---|---|---|---|---|
| 1 | [HiAPIAI/awesome-ai-video-workflows](https://github.com/HiAPIAI/awesome-ai-video-workflows) · [模板 f4a2a7e](https://github.com/HiAPIAI/awesome-ai-video-workflows/blob/f4a2a7e720e49248f6680c1c3f44cd22cb79ffb3/templates/product-brief.example.json#L2-L46) | 2026-12-17 · 38 | MIT | 将外形锚点、已核卖点、禁用语、权利、费用和发布授权拆开。 | 商品卡的起点。来源补上规格、适用市场、版本和失效时间。 |
| 2 | [google-marketing-solutions/scene-machine](https://github.com/google-marketing-solutions/scene-machine) · [源码 917a406](https://github.com/google-marketing-solutions/scene-machine/blob/917a406390230b33aa2879699fe43c4eb7e0bf0d/actions/write_products_script.py#L213-L252) | 2026-12-04 · 52 | Apache-2.0 | 逐场检查商品 ID 与图片 ID 是否属于允许组合，失败重试并可终止。 | 延伸到 SKU、画面和证据三者一致。保留本地项目，省去 Gemini、GCS 编排。 |
| 3 | [yongyingZou/codex-tiktok-video-factory](https://github.com/yongyingZou/codex-tiktok-video-factory) · [源码 37ad357](https://github.com/yongyingZou/codex-tiktok-video-factory/blob/37ad357081e390248d93ff6a2c8898eb106be7c3/plugins/codex-tiktok-video-factory/skills/tk-product-video-factory/scripts/pipeline.py#L450-L500) | 2026-08-19 · 49 | MIT | 检查逐句证据、素材审查数量及基准片批准，再开放批量渲染。 | 最接近本仓 CLI。引入逐句覆盖和批量前置条件，沿用本仓审查与台账。 |
| 4 | [xixihhhh/clipforge](https://github.com/xixihhhh/clipforge) · [源码 5f4634c](https://github.com/xixihhhh/clipforge/blob/5f4634c25bc097bc01661362fd6e22582a79efa5/src/lib/variant-matrix.ts#L488-L515) | 2026-12-18 · 1728 | AGPL-3.0 | 候选组合按预计单价计算预算，支持拒绝或裁剪。另有商品导入、价格叠层与复盘。 | 适合做端到端参照。选择整组拒绝，避免破坏配对。AGPL 代码不并入本仓。 |
| 5 | [google/product_video_ads](https://github.com/google/product_video_ads) · [源码 798f586](https://github.com/google/product_video_ads/blob/798f586dba65905380a4566c5e1bf49c7fc13a14/appsscript/src/videoRequest.ts#L195-L225) | 2026-04-17 · 75 | Apache-2.0 | 由底片、音频、时间区间和位置配置生成校验值，未变化的广告组可跳过。 | 把价格和优惠单独渲染。补计素材字节指纹，避免同名文件替换漏检。 |
| 6 | [xianyu110/ecommerce-video-skills](https://github.com/xianyu110/ecommerce-video-skills) · [源码 9c5363e](https://github.com/xianyu110/ecommerce-video-skills/blob/9c5363ea354c720d88762832763d94554c2afece/scripts/assemble.py#L222-L295) | 2026-12-07 · 196 | MIT | 逐镜配音、按语音或指定时长排镜，产出时间表、字幕及成片。 | 借测长与字幕同步。需重做原声保留、超长处理与 GPU 路径。 |
| 7 | [nutllwhy/ai-selling-video](https://github.com/nutllwhy/ai-selling-video) · [技能 9bd00d3](https://github.com/nutllwhy/ai-selling-video/blob/9bd00d3784a4ce8fb2da8a5049ce8d8b2d290052/ai-selling-video/SKILL.md#L84-L142) | 2026-10-10 · 120 | MIT | 逐张核商品与操作动作，区分主播口播主线和商品补画面。 | 保持真人讲解连续。原图单列为依据，生成图不能替代原件。 |
| 8 | [JuneYaooo/self-media-compliance-review](https://github.com/JuneYaooo/self-media-compliance-review) · [源码 adadcaf](https://github.com/JuneYaooo/self-media-compliance-review/blob/adadcaf197496a4ad5b5fdc056a0ce36cbafc1f6/tools/compare_product_link.py#L197-L244) | 2026-10-12 · 152 | MIT | 检查口播规格、页面价和 SKU 价格，能返回待核验。 | 可复用检查维度。先锁唯一 SKU，再检完整组合，平台规则另查原文。 |
| 9 | [bytedance/agentkit-samples](https://github.com/bytedance/agentkit-samples) · [提示词 fa710a6](https://github.com/bytedance/agentkit-samples/blob/fa710a6692463993df80f2c57d3444914b369ffe/python/02-use-cases/ad_video_gen/prompt.py#L17-L38) | 2026-12-18 · 510 | Apache-2.0 | 商品信息和可选公网图形成四宫格，展示后继续调用一次图生视频。 | 借四格预览。私有图不默认外发，展示不能代替授权，四格也未必是四次计费。 |
| 10 | [AtlasCloudAI/atlas-marketing-studio](https://github.com/AtlasCloudAI/atlas-marketing-studio) · [源码 18ec178](https://github.com/AtlasCloudAI/atlas-marketing-studio/blob/18ec178052f6f97612813997613d88ce34b02fc5/src/lib/drama/prompt.ts#L62-L81) | 2026-07-23 · 69 | MIT 声明待核 | 每段有角色、商品出镜标志、时长、动作、对白和钩子。 | 用于剧情植入。将布尔标志细化为商品角色和主张映射。许可需核。 |

### 选品、脚本、对标与制作工具

| 序号 | 项目与固定证据 | 默认分支提交日 · 星标 | 许可线索 | 所查路径的行为 | 本仓取舍 |
|---|---|---|---|---|---|
| 11 | [creatify-ai/video-ad-generator](https://github.com/creatify-ai/video-ad-generator) · [技能 d35e249](https://github.com/creatify-ai/video-ad-generator/blob/d35e249fd956d600731cb6b23499ebe2adfbe7c5/SKILL.md#L15-L92) | 2026-03-03 · 81 | MIT | 创意简报与开场类型可单用，批量自动化另有厂商 API。 | 装进现有钩子库，排除自动生成虚构证言和强制接入服务。 |
| 12 | [yhslgg-arch/douyin-xuanpin](https://github.com/yhslgg-arch/douyin-xuanpin) · [源码 ea0e11e](https://github.com/yhslgg-arch/douyin-xuanpin/blob/ea0e11ef6b98ae50802232c2631c7de3b5c01546/scripts/build.py#L25-L64) | 2026-12-08 · 45 | MIT | 按周汇总达人排名、商品、视频和交易相关字段。 | 只接有权使用的导出表，区分榜单观察和自家商品事实。 |
| 13 | [HanyuanWang/LiveStream-Agent-Studio](https://github.com/HanyuanWang/LiveStream-Agent-Studio) · [源码 1614dfa](https://github.com/HanyuanWang/LiveStream-Agent-Studio/blob/1614dfa166f7eb34f5cd9e7c6231de48c5d423c0/live_retro_agent/src/live_retro_agent/analysis.py#L139-L238) | 2026-08-24 · 1962 | MIT | 识别不同列名的订单、售后和分钟流量，按起始时间对齐。 | 直播片段与点击峰值配对为候选。时间相邻不能证明转化原因。 |
| 14 | [Kianzzz/book-sales-video](https://github.com/Kianzzz/book-sales-video) · [技能 4bbd3eb](https://github.com/Kianzzz/book-sales-video/blob/4bbd3eb75f8788f873f8ece29a53ea793ec7ed62/SKILL.md#L103-L135) | 2026-08-10 · 263 | MIT | 书名、记录和版本精确匹配，歧义时列出候选。 | 用作多规格消歧案例。图书引用与素材权利要另查。 |
| 15 | [liangdabiao/ecom-video-seedance-prompt](https://github.com/liangdabiao/ecom-video-seedance-prompt) · [模板 620a065](https://github.com/liangdabiao/ecom-video-seedance-prompt/blob/620a0658a745ba6e43a605ec6e87a4695c9e2015/references/storyboard-schema.md#L3-L23) | 2026-11-18 · 152 | 未识别 | 记录采样、切点、内容结构、钩子、节奏、卖点和行动引导。 | 对标只取节奏和拍法。换人或照原片复刻继续走已有七步。 |
| 16 | [autoagc/linkpix-skills](https://github.com/autoagc/linkpix-skills) · [技能 58f7e42](https://github.com/autoagc/linkpix-skills/blob/58f7e426e157368209cb4cd4a5006b6bc1a1ae07/skills/linkpix-ad-film/SKILL.md#L68-L91) | 2026-12-21 · 66 | MIT | 用任务状态取成片 URL 和扣点数据，区分广告大片、常规带货与分镜路径。 | 参考费用核销和失败提示。服务、凭据和资产授权单独处理。 |
| 17 | [AKA-liang/one-daihuo](https://github.com/AKA-liang/one-daihuo) · [源码 7990fd6](https://github.com/AKA-liang/one-daihuo/blob/7990fd637f1b5095404bf5ac5f5e4c738a413304/src/lib/script-engine/generator.ts#L133-L161) | 2026-12-20 · 13 | MIT 声明待核 | 镜头用途与视觉来源分开校验，非法来源有自动生成兜底。 | 取分类。证明操作的实拍缺失时禁止切成 AI 生成。 |
| 18 | [dramaclaw/dramaclaw](https://github.com/dramaclaw/dramaclaw) · [工作流 6a45d77](https://github.com/dramaclaw/dramaclaw/blob/6a45d771e974fff38ff758f4bf221f7ee9932cbb/.hermes/skills/workflows/references/product-video.md) | 2026-12-18 · 5556 | Elastic 2.0 等 | 按商品图、功能、说明、受众、场景和禁用说法收集资料。 | 已有长短片工作室可承载，只参考输入分级。仓库有自定义分发条件。 |
| 19 | [wuchenhao582221966/douyin-xhs-product-video](https://github.com/wuchenhao582221966/douyin-xhs-product-video) · [源码 2a6cc81](https://github.com/wuchenhao582221966/douyin-xhs-product-video/blob/2a6cc818b575c9d46e4317a892e2b911bf115adf/core/script.py#L9-L72) | 2026-08-12 · 18 | MIT | 首尾固定，中间轮换卖点句，分抖音和小红书。 | 可作低成本基线。不同平台须改变论证和示范，单纯轮换文案难验证。 |
| 20 | [mytu-lub/shopee-product-video-agent](https://github.com/mytu-lub/shopee-product-video-agent) · [源码 cfcdfc4](https://github.com/mytu-lub/shopee-product-video-agent/blob/cfcdfc4271fab1bf0a93d2c41da3896da33fc4ab/product_video_gen/generate_product_video.py#L149-L247) | 2026-07-28 · 0 | MIT | 照片运动、旁白及合成分函数。 | 只有静图时走图文展示，绝不将推拉当成功能证据。上传模块不接。 |

### 广告重剪、商品识别、评测与后期

| 序号 | 项目与固定证据 | 默认分支提交日 · 星标 | 许可线索 | 所查路径的行为 | 本仓取舍 |
|---|---|---|---|---|---|
| 21 | [google-marketing-solutions/vigenair](https://github.com/google-marketing-solutions/vigenair) · [源码 2354425](https://github.com/google-marketing-solutions/vigenair/blob/23544257ba99ccf9df0df2a3aa782d02fa7ca4f6/service/combiner/combiner.py#L76-L204) | 2026-11-30 · 250 | Apache-2.0 | 分开表示时间段、成片变体、画幅和音轨处理。 | 同一授权素材剪多版时保留源入点、出点和语音连续性。整套依赖云服务。 |
| 22 | [google-marketing-solutions/abcds-detector](https://github.com/google-marketing-solutions/abcds-detector) · [评测定义 bb995ae](https://github.com/google-marketing-solutions/abcds-detector/blob/bb995ae7e2dc7bf358231d10c214bac5a5ed0d53/features_repository/shorts_features.py#L299-L345) | 2026-12-02 · 78 | Apache-2.0 | 给商品特写设计占屏比例、可辨性和时长评估。 | 把首次看清商品、演示完整性列入观察项。其比例阈值不直接作为平台硬规则。 |
| 23 | [google-marketing-solutions/shoppable-video](https://github.com/google-marketing-solutions/shoppable-video) · [说明 dd2836c](https://github.com/google-marketing-solutions/shoppable-video/blob/dd2836cc96a7e049381ffcab62669806de3d6da5/README.md#L14-L28) | 2026-12-11 · 5 | Apache-2.0 | 先识别片中商品、再检索相似商品，批准后关联 Google Ads。 | 只建议同款候选，发布需精确确认落地 SKU。相似商品不能自动挂车。 |
| 24 | [GoogleCloudPlatform/genmedia-izumi-agent](https://github.com/GoogleCloudPlatform/genmedia-izumi-agent) · [测试 6c2014a](https://github.com/GoogleCloudPlatform/genmedia-izumi-agent/blob/6c2014af95a2468867f7fd96e8d7b0e0fac1c188/tests/demos/ads_x/tools/storyboard/test_product_mode_art_direction.py#L25-L59) | 2026-11-05 · 77 | Apache-2.0 | 纯商品模式测试人像术语泄漏，人物模式仍保留人像指导。 | 给现有提示词评测加正反例，防止纯商品镜自动长出模特。 |
| 25 | [dimospapadopoulos/brand-videogen-eval](https://github.com/dimospapadopoulos/brand-videogen-eval) · [源码 bca3dc2](https://github.com/dimospapadopoulos/brand-videogen-eval/blob/bca3dc28b66f9bf5e03adbf173d4f6bda83eddd7/src/vgeval/judge/defects.py#L23-L46) | 2026-09-19 · 1 | BSD-3-Clause | 用原图与帧检测物件增减、形变、运动及标志文字损坏。 | 借缺陷分类。外部多模态判断有费用与误差，保留人工复核。 |
| 26 | [GuanYixuan/pyJianYingDraft](https://github.com/GuanYixuan/pyJianYingDraft) · [说明 1e22847](https://github.com/GuanYixuan/pyJianYingDraft/blob/1e228479dda361e312e85f6037002346cf6dca9a/README.md#L85-L92) | 2026-10-14 · 5332 | Apache-2.0 | 列出剪映版本和批量导出的可见控件限制。 | 先导可编辑草稿，实机核对版本。新版自动导出不作首期交付承诺。 |
| 27 | [harry0703/MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo) · [源码 3140927](https://github.com/harry0703/MoneyPrinterTurbo/blob/3140927f3357baf0e6c5d7cde2c3a790fe787d6d/app/services/task.py#L490-L572) | 2026-12-21 · 150093 | MIT | 脚本、搜索词、任务文件和自带音频分步骤处理。 | 通用生产组织可参考，关键词素材只能做环境铺垫。规模和星数不能证明商品一致。 |
| 28 | [Huanshere/VideoLingo](https://github.com/Huanshere/VideoLingo) · [源码 7c658ff](https://github.com/Huanshere/VideoLingo/blob/7c658ff8ba17542325b0d63bfb99e1e24dc9f798/core/_8_2_dub_chunks.py#L15-L55) | 2026-12-17 · 19745 | Apache-2.0 | 比较口播估时、可用时长，再处理句块。 | 多语言重排时间轴，数字、单位、规格及品牌由审核词表约束。 |
| 29 | [modelscope/FunASR](https://github.com/modelscope/FunASR) · [源码 e615e7d](https://github.com/modelscope/FunASR/blob/e615e7dc0ad7efd15f6bf841b86ccf259d6aa1d6/funasr/utils/timestamp_tools.py#L143-L184) | 2026-12-21 · 21362 | MIT | 提供分句与时间戳处理。 | 先复用本机语音转写能力，按时间比对成片台词。模型和权重另验。 |

### 任务、直播、数字人与投放

| 序号 | 项目与固定证据 | 默认分支提交日 · 星标 | 许可线索 | 所查路径的行为 | 本仓取舍 |
|---|---|---|---|---|---|
| 30 | [D884565/VidMuse](https://github.com/D884565/VidMuse) · [源码 51ae84c](https://github.com/D884565/VidMuse/blob/51ae84c3f9f574d16a01a2706e0cf613f16e6336/backend/v1/app/generate/service/stages/video_workflow.py#L52-L90) | 2026-06-10 · 8 | MIT | 检查项目状态与图片，已有运行中任务时复用，再排队。 | 借任务去重和状态恢复。现阶段无需再引入队列服务。 |
| 31 | [xixihhhh/hotclip](https://github.com/xixihhhh/hotclip) · [源码 91978a4](https://github.com/xixihhhh/hotclip/blob/91978a407518a3c4c53e159cac895cdafd4d95a7/src/core/highlight/gate.ts#L101-L139) | 2026-12-18 · 601 | AGPL-3.0 | 检查半截话、未说完和抢话。 | 直播候选另检商品切换与限时价，按完整操作重切。只取评审问题。 |
| 32 | [PeterH0323/Streamer-Sales](https://github.com/PeterH0323/Streamer-Sales) · [源码 11acb44](https://github.com/PeterH0323/Streamer-Sales/blob/11acb44b62edb93a1902d356f9c8b6f10a535cc8/server/base/routers/streaming_room.py#L276-L304) | 2025-03-08 · 3823 | AGPL-3.0 | 直播商品上下文连接历史、工具与检索回答。 | 借商品问答提炼购买顾虑。直播推理、数字人全栈成本高于首期需求。 |
| 33 | [Kedreamix/Linly-Talker](https://github.com/Kedreamix/Linly-Talker) · [说明 dc831b3](https://github.com/Kedreamix/Linly-Talker/blob/dc831b3eea1202728c45042dd92de73ade8c3abd/README.md#L1106-L1112) | 2026-02-10 · 3489 | MIT | 上层为 MIT，引用模型和代码仍需逐项核查。 | 数字人只作可选主持轨，人物、声音与模型分别登记授权。 |
| 34 | [TikTok/tiktok-business-api-sdk](https://github.com/TikTok/tiktok-business-api-sdk) · [SDK f809c39](https://github.com/TikTok/tiktok-business-api-sdk/blob/f809c396520df2d7b201a9ccc5378d822b728ed3/python_sdk/business_api_client/api/reporting_api.py#L31-L54) | 2026-02-27 · 244 | MIT | GMV Max 报表需要广告主、店铺、维度、指标、时间范围和令牌。 | 先按人工导出字段建模。广告报表不能代替自然流或全店订单，未验证账号权限。 |

### 对照案例、降级方案与许可边界

| 序号 | 项目与固定证据 | 默认分支提交日 · 星标 | 许可线索 | 所查路径的行为 | 本仓取舍 |
|---|---|---|---|---|---|
| 35 | [aaadanzghe/ecommerce-content-agent](https://github.com/aaadanzghe/ecommerce-content-agent) · [源码 029d198](https://github.com/aaadanzghe/ecommerce-content-agent/blob/029d1985231e1f395aa87efc7e8a556411af890d/agent-app/agent-core/src/ecommerce_agent/providers/video_client.py#L250-L285) | 2026-08-13 · 126 | MIT | 存在模拟任务和占位文件，配置另有 API 路径。 | 模拟适合离线测试。交付只接受可解码文件、对应回执和真实审核。 |
| 36 | [zyy/tiktok-dropship-automation](https://github.com/zyy/tiktok-dropship-automation) · [源码 19dccac](https://github.com/zyy/tiktok-dropship-automation/blob/19dccacd5e20bf1d48b74309b5b5837861c5a711/ai_video_generator/generator.py#L265-L298) | 2026-03-20 · 57 | 未识别 | 合成依赖缺失时存在占位输出分支。 | 拒绝只按扩展名或进度判断。无明确许可，排除整合。 |
| 37 | [harshith-vaddiparthy/UGC-dashboard](https://github.com/harshith-vaddiparthy/UGC-dashboard) · [源码 274c42c](https://github.com/harshith-vaddiparthy/UGC-dashboard/blob/274c42cc56864fb34c17b56e4743386aa4332e3f/lib/workflow/executor.ts#L6-L34) | 2026-07-27 · 31 | MIT | 部分前置步骤用等待模拟进度，演示模式返回固定样片。 | 可参考流程展示。不可把按钮或完成状态作为商品分析或出片证据。 |
| 38 | [JimmyJiang967/ugc-product-video-skill](https://github.com/JimmyJiang967/ugc-product-video-skill) · [许可 a413eaa](https://github.com/JimmyJiang967/ugc-product-video-skill/blob/a413eaa2d83a1285c1bef2353d80304e914c4b17/LICENSE#L1-L6) | 2026-08-11 · 0 | 非商用 | PolyForm Noncommercial，另有明确商用书面许可要求。 | 不引入商业路径。即使有 JSON 检查，也要独立核验原片。 |
| 39 | [lorena-bordonaba-pau/product-studio](https://github.com/lorena-bordonaba-pau/product-studio) · [技能 bfdccfe](https://github.com/lorena-bordonaba-pau/product-studio/blob/bfdccfe4ffabcf26ae5faf5c5b71021e4b4d0392/skills/product-photography/references/video.md#L51-L60) | 2026-07-10 · 7 | MIT | 从已确认图片起步，检查抽帧变色、形变与机位，限制重试。 | 适合外观展示。连续失败回到实拍或原图，保留失败记录。 |
| 40 | [Samin12/ai-ads-autopilot](https://github.com/Samin12/ai-ads-autopilot) · [源码 62a718a](https://github.com/Samin12/ai-ads-autopilot/blob/62a718a9e47b546857655a3dcf09ccd2ac683537/src/video_gen.py#L12-L26) | 2026-04-17 · 2 | 未识别 | 所查 HeyGen 通路传头像、口播和声音，未见同款商品图直传。 | 可研究讲解镜头，商品镜另取已验证资产。许可待核。 |
| 41 | [Rudrabha/Wav2Lip](https://github.com/Rudrabha/Wav2Lip) · [说明 bac9a81](https://github.com/Rudrabha/Wav2Lip/blob/bac9a81e63ecc153202353372e5724b83d9e6322/README.md#L207-L232) | 2025-06-22 · 13316 | 公开版非商用 | 作者区分商业版本与公开研究版本，后者有非商用声明。 | 公开研究版本排除带货商用默认依赖。 |
| 42 | [TMElyralab/MuseTalk](https://github.com/TMElyralab/MuseTalk) · [说明 6996383](https://github.com/TMElyralab/MuseTalk/blob/69963839c0cdb66f63a6530c98a329dc3015138b/README.md#L547-L572) | 2026-12-17 · 7287 | MIT | 代码与模型授权有分层说明，FAQ 另提示向 HDTF 核实。 | 逐版本确认权重、第三方依赖与肖像授权后再评估。 |
