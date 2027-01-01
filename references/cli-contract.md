# CLI 契约（agent 调用面）

> 本文件是脚本输出与退出码的单一权威源。agent 调本技能的脚本前读这一页，不必逐个 `--help` 试探。
> 变更纪律：新增脚本或改退出码必须同步本文件，`scripts/check_skill.py` 会核对索引完整性。

## 目录

- [一、退出码契约](#一退出码契约)
- [二、两种输出格式](#二两种输出格式)
- [三、JSON 输出结构](#三json-输出结构)
- [四、脚本分类：谁有 --json](#四脚本分类谁有---json)
- [五、错误消息规范](#五错误消息规范)
- [六、已知的语义特殊性](#六已知的语义特殊性)
- [七、agent 调用推荐姿势](#七agent-调用推荐姿势)

## 一、退出码契约

所有脚本共用一张表。判读退出码**先看表再决定动作**，不要只判 `== 0`。

| 码 | 含义 | agent 该做什么 |
|---|---|---|
| `0` | 通过 / 成功 / 无异常 | 继续下一步 |
| `1` | 检查不通过（有 findings 需要修） | 读输出定位问题，改产物，重跑 |
| `2` | 用法错误 / 路径不存在 / 缺依赖 / 未执行 | **不要重试**。检查参数与路径，或补依赖 |
| `3` | 前置条件不满足（拒绝执行） | **不要原样重试**。需先改状态或加显式 flag |
| `4` | 环境或输入损坏（工具无法完成） | 需人工介入。换输入或修环境 |

判读要点：

- **`2` 不是「检查失败」**，是「这次根本没检查成」。把它当 `1` 处理会导致 agent 反复改一个没问题的产物。
- **`3` 一定不能盲目重试**。各命令的 `3` 有不同前置条件，见[第六节](#六已知的语义特殊性)。
- **无参数调用返回 `2`** 是正确行为。若某脚本无参返回 `0`，那是缺陷（历史上 `check_scene_plates.py` 与 `gen_scene_sheet.py` 曾如此，v3.1.0 已修并加 selftest 守卫）。

## 二、两种输出格式

每个会返回数据的脚本都支持两种形态（官方 MCP 最佳实践要求）：

- **人类可读（默认）**：中文散文与表格，给自己看、给用户看。
- **机器可读（`--json`）**：结构化字段，给 agent 解析。

`--json` 只影响 stdout 的形态，不影响退出码，也不改变检查逻辑。

**一条必须记住的例外**：`--json` 保证「**真的执行了检查**时输出可解析」，**不保证用法错误时输出 JSON**。参数缺失、路径不存在这类 `exit 2` 场景下，脚本通常直接打印 argparse 的 usage 或一行中文提示。

所以 agent 的正确读法是：**先判退出码，再决定要不要解析 JSON**。

```python
if rc == 2:
    read_stderr_text()        # 用法错，别试图解析 JSON
elif rc in (0, 1):
    data = json.loads(stdout) # 检查真跑过，JSON 必定可解析
```

为什么不做成「错误也输出 JSON」：那要在每个脚本的每条早退路径上加分支，代码量与重复度都高，而 `exit 2` 本身已经足够 agent 精确分支。契约用一条规则覆盖，比给 11 个脚本各加十处 JSON 打印更省。

## 三、JSON 输出结构

### 门禁类脚本（检查产物是否合格）

统一形态：

```json
{
  "ok": true,
  "findings": [
    {
      "level": "FAIL",
      "rule": "S2",
      "file": "第1集/剧本.md",
      "line": 12,
      "msg": "集号与目录不一致：目录第1集，正文写第2集",
      "fix": "把正文集号改成第1集，或把文件移到第2集目录"
    }
  ],
  "summary": {"total": 1, "fail": 1, "warn": 0}
}
```

字段含义：

| 字段 | 类型 | 说明 |
|---|---|---|
| `ok` | bool | 等价于退出码 0（`summary.fail == 0`） |
| `findings[].level` | `"FAIL"` / `"WARN"` | FAIL 阻断，WARN 不阻断 |
| `findings[].rule` | str | 规则编号（如 `S2`、`C11`、`K7`），用于定位与统计 |
| `findings[].file` | str | 相对项目根的文件路径；无文件粒度时为空串 |
| `findings[].line` | int | 行号；无行粒度时为 `0` |
| `findings[].msg` | str | 问题描述（中文，说清是什么错） |
| `findings[].fix` | str | **修法**（官方要求 actionable error messages；能给出就给出） |
| `summary` | obj | `total` / `fail` / `warn` 三个计数 |

### 聚合类脚本（一次跑多个门禁）

`studio.py check --json` 在门禁结构外面再加一层：

```json
{
  "project": "<绝对路径>",
  "ok": false,
  "results": [
    {
      "name": "check_refs 素材与 @引用",
      "ok": false,
      "exit": 1,
      "findings": [
        {"level": "FAIL", "rule": "R1", "file": "04_剧本/第1集/剧本.md", "line": 7,
         "msg": "引用了不存在的素材：@顾寒", "fix": "把 05_资产/顾寒.png 补上，或改提示词里的名字"}
      ],
      "output": "<子脚本原始输出，作为兜底保留>"
    }
  ],
  "summary": {"total": 1, "passed": 0, "failed": 1},
  "repair": {
    "items": [{"index": 0, "tool": "check_refs", "level": "FAIL", "rule": "R1", "rules": ["R1"],
               "title": "素材引用", "target": "04_剧本/第1集/剧本.md", "line": 7, "count": 1,
               "fix": "核对 @名称 与素材文件名，补齐缺少的参考图。"}],
    "warning_count": 0, "require_review": false,
    "argv": ["<Python>", "<技能根>/scripts/studio.py", "check", "<作品目录>"]
  }
}
```

`repair.items` 对每个失败或有警告的检查给一个定位，失败优先，同一检查兼有警告时展示失败。`index` 是 `results` 的零基下标。`line=0` 表示没有可靠行号。详细原因与全部警告读 `results[index].findings`，`output` 可能截断。`repair.argv` 用于复查，保留逐镜验收、报告和分集范围，默认全量重算。需要 JSON 时自行在数组末尾加 `--json`。

`check --episode N` 的响应另含 `episode` 与 `scope=episode_with_project_checks`。只限定本集剧本、提示词、分镜和清单，共用检查仍可报告其他集的引用问题。`--require-review` 必须覆盖整个作品。指定无效集号、形态不符或组合冲突时退出 2。`check --brief` 只改变终端显示。

### 查询类脚本（返回数据而非检查结果）

`studio.py status` / `impact_graph.py query` / `task_ledger.py report` / `estimate_cost.py` 等返回业务数据，结构各自定义但都满足：

- 顶层是对象（不是数组）；
- 所有键为英文短名；
- 不出现 `Path` 等不可序列化对象（`--json` 必定可被 `json.loads` 解析）；
- 时间字段用 `YYYY-MM-DD HH:mm:ss` 格式字符串。

## 四、脚本分类：谁有 --json

### 门禁类（检查产物）

| 脚本 | `--json` | 主要 rule 前缀 | 用途 |
|---|---|---|---|
| `check_script.py` | 有 | `S*` | 剧本结构、占位、钩子、台词预算 |
| `validate_storyboard.py` | 有 | `C*` | 分镜 JSON 结构、场景覆盖 C11、静帧空词 C12 |
| `check_refs.py` | 有 | `R*` | @引用 vs 素材文件名断链 |
| `lint_prompt.py` | 有 | `L*` | 提示词空词、运镜歧义、动作衔接 |
| `check_scene_plates.py` | 有 | — | 场景板字段与跨文件引用 |
| `review_check.py` | 有 | — | 审查记录格式是否空壳 |
| `manifest.py verify` | 有 | `manifest` | 相邻段同源核对 + 提示词哈希 |
| `check_seams.py` | 有 | — | 接缝 SSIM 量化 |
| `qa_batch.py` | 有 | `manifest` 等 | 旧数组用 `--json`，完整验收对象用 `--report-json` |
| `check_skill.py` | 有 | `K*` | 技能本体规范体检 |
| `short_plan.py` | 有 | `short_plan` | 口播预算与时间轴，脚本模式返回 findings |

### 聚合类

| 脚本 | `--json` | 说明 |
|---|---|---|
| `studio.py route` | 默认 | 全程只读。新作品无路径时 `next_step=ask_root` 并给出 `question`。路径明确时 `next_step=prepare` 并给出 `prepare` 数组。已有作品查询按 `read_only=true` 的 `command` 执行。范围有歧义时返回 `action=clarify` 并退出 2 |
| `studio.py prepare` | 有 | [目录和素材投放](project-files.md)。首次只建目录，返回 `directories`、新增数量 `created` 和 `guide[]`（`label`、绝对路径 `path`、相对路径 `relative`、文件数 `count`、项目相对路径列表 `files`）。短剧支持 1 至 1000 集。`--materials ready/none/provided` 仅复核。退出 0 表示目录已核对，遇 `resolve_materials` 先处理 `issues` 和 `audit`。只有 `verify_materials` 给出完整 `init` 数组，绑定本次投放和参数。目录冲突、参数错误或建档版本失效退出 2 |
| `studio.py keys` | 无 | 仅在已建档工程按需补齐四个空占位，不读取或改写已有文件 |
| `studio.py archive` | 有 | `--project` 原位封存，重复 `--file` 指定废弃件，`--list`、`--verify ID` 只读，`--restore ID` 恢复。变更须带 `--apply`，核对 `applied`、`id`、`state`、`moves`，列表见 `records`。冲突、异常或拒绝执行退出 2。封存后 `status` 含 `archive_id` |
| `studio.py status` | 有 | 十段或复刻七步，`next` 为生产阶段，`guide` 为接续动作。`--episode N` 设置 `focus_episode`，`--brief --json` 只返回识别字段与 `guide` |
| `studio.py files` | 有 | [作品文件管理](project-files.md)。默认只读盘点，`--apply` 才按本次检查的 `moves` 归类。`review` 和 `duplicates` 需逐项核对。盘点发现 `conflicts` 时退出 1，整批不移动。不支持的布局或参数错误退出 2 |
| `studio.py board` | 无 | 默认不运行机检。`--check` 和 `--require-review` 失败也生成看板并退出 1。复刻使用外部审核，前者仅展示进度，后者退出 2 |
| `dual_review.py` | 有 | `--json` 和 `--no-write` 都不写页面。单集摘要包含 `segments/whole/ready/gaps/out`，`--all --json` 返回 `ready/out/episodes[]`，每集有 `episode` 和单集摘要。`ready` 只统计两轨是否有文件。缺轨退出 1，输出冲突、目录错误或误用复刻根退出 2 |
| `commerce.py` 全部子命令 | 有 | [单品带货](commerce-video.md)。`check --stage script/generate/render/release/auto` 任选一个阶段。按 `ok` 和 `state` 判定，`ready` 仅指所选阶段。写入命令缺省预览，传 `--apply` 才写入。未通过或待批准退出 1，参数错误退出 2 |
| `studio.py check` | 有 | 按项目产物选检查项。有连续性台账时核对分镜与跨镜状态，有任务台账时核对生成输入。定稿可加 `--require-review`，输出 `results[]` |
| `review_ledger.py gate` | 有 | 逐镜验收。返回 `ok`、`expected`、`reviewed`、`bad_lines`、`findings` 和 `summary`，不含审片备注 |
| `continuity.py init/check/history/brief/refresh` | 有 | 建模板、检查、按实体查询、提取单镜要点、人工核准后更新单镜指纹 |

### 查询 / 生成类

| 脚本 | `--json` | 说明 |
|---|---|---|
| `impact_graph.py query` | 有 | 改稿影响面（素材 → 镜 → 段） |
| `task_ledger.py report/recover` | 有 | 成本汇总、当前待回执和已被替换的未核销任务 |
| `task_ledger.py submit/result/cancel/settle` | 有 | 单次登记回执。可加 `--request-id` 让同一操作安全重放 |
| `generation_trace.py preview/show/verify` | 有 | 预检输入、回看历史、复查当前来源与产物。默认隐藏提示词正文 |
| `prompt_compiler.py compile` | 有 | 从意图和目标编译模型专用稿，默认隐藏原文。仅传 `--output` 时新建规格 |
| `media_qc.py inspect/verify` | 有 | 本地技术与语义证据、回看页和原片核对。不会自动登记人工结论 |
| `prompt_eval.py run/report` | 有 | 离线样本的逐稿预期与实测、项目的逐次实审与费用 |
| `prompt_eval.py calibrate` | 有 | 正式审片失败索引、按集留出和模型版本统计。无证据时退出 1 |
| `prompt_eval.py catalog/strategies` | 有 | 只读策略目录、相邻重试对照。无可比证据时 `strategies` 退出 1 |
| `blind_review.py prepare/vote/report` | 有 | 生成双片对照、登记偏好、统计分组胜负。仅前两项写入本地评测目录 |
| `estimate_cost.py` | 有 | 出片积分估算 |
| `measure_ref.py probe/diff` | 有 | 参考片与成片同一把尺测量 |
| `novel_index.py candidates` | 有 | 读取作品的原著主索引，生成分集区间建议 |
| `cleanup_guard.py` | 有 | `--json` 始终只读，返回 `movable`、`hazards`、`skipped` 和 `applied=false`。执行移动时单用 `--apply` |

### 无 `--json`（纯人类可读或纯写盘）

`init_project.py` / `make_grid.py` / `concat_clips.py` / `trim_clips.py` / `gen_script.py` / `archive_old_docx.py` / `fix_table_pagination.py` / `style_code_blocks.py` / `sync_entity.py` / `check_double_root.py` / `gen_scene_sheet.py` / `novel_index.py index` / `archive_history.py` / `input_freeze.py`。

这些是「做一件事」而非「查一件事」的脚本，agent 只需判退出码，不需要解析输出。需要机读进度时读它们落盘的产物文件。

## 五、错误消息规范

参考官方工具设计指南，错误消息要能被 agent 直接用来决定下一步：

- **说清是什么错**，不要只报「失败」；
- **给出修法**（JSON 的 `fix` 字段，人类可读输出的「修法：」行）；
- **能列出候选就列**：路径不存在时尽量列出同目录下的真实候选；
- **不要暴露 traceback 作为唯一信息**：未被捕获的异常应转成人话。

## 六、已知的语义特殊性

- `status` 的 `guide` 包含 `kind`、`stage`、`title`、`reason`、`target`、`argv`，分集动作另有 `episode`。`target` 相对作品根，`argv` 含实际本机路径，请按参数数组运行。`episodes_detail[].step` 保留各集建议。待回执或异常台账优先于分集工作，`next=null` 只表示没有更后面的制作阶段，不能据此判定验收通过。
- `studio.py files 作品 --json` 用于中文独立布局，执行归类前须补齐管理、剧本或脚本、分镜分区。`ok=true` 表示没有阻断冲突，仍需看 `review` 和 `duplicates`。检查 `moves[].action` 区分归位和留档，`applied=true` 时按 `receipt` 找到本次移动记录。`--json` 可与 `--apply` 同用。
- 复刻 `check --json` 返回 `skipped=true`、`ok=null`，不会运行十段机检。看板只保留文件位置、状态、规则和提示等摘要，导出前仍应检查片名和文件名是否适合分享。

### 提示词与同源检查

- `studio.py check` 读取独立提示词目录的 Markdown、TXT 稿，以及短视频脚本与分镜目录 Markdown 的画面表。旧版共用集目录的剧本不按整篇提示词检查。表格只读画面、提示词和运镜列，见 `prompt-craft.md` 第九节。分镜 JSON 的 C12 只核对空词，不要求静帧提供运镜或步态。
- `lint_prompt.py --text 稿件.md --line general --json` 按标题和空行分段，`--table 脚本.md --json` 只看表格。表格默认 general，纯稿与 LOOK 旧入口默认 walk。JSON 保留 `prompts_checked`、文件、行号与修法。L00 是空画面或列错位，L01 是空词，L02/L03 检查运镜歧义，L04–L09 覆盖运镜数量、步态、起止景别和速度、完成态、负面词与抖动。L10/L11 只提示机位冲突和连续镜状态差异。
- `short_plan.py --script 脚本.md --json` 保留 `issues`、`notes`、`segments`、`chars`、`target`，并提供 `ok`、`findings`、`summary`。`--target 60 --json` 可单独返回预算对象。只有时间区间能检查重叠、断档和倒序。分镜节拍不计入镜头数。

当同批各镜使用不同提示词，且分镜 JSON 的 `shots[].video_prompt` 记录了实际使用的逐镜动态正文，可在清单建立后运行以下命令。从工作室根目录运行，示例项目名为 `作品`，`视频段/1.mp4` 对应镜号 `1`。核实原始生成记录后才回填。回填只能证明登记内容与当前来源一致，无法追溯证明生成服务当时使用了这段文字。

```bash
python scripts/manifest.py backfill-hash "作品/07_分镜/第1集/视频段" --backfill-hash "作品/07_分镜/第1集/sb.json" --prompt-field video_prompt
python scripts/manifest.py verify "作品/07_分镜/第1集/视频段" --strict-hash --json
python scripts/qa_batch.py "作品/07_分镜/第1集/视频段" --report-json
```

所有参检段需逐镜审核定稿才能通过。省略 `--prompt-field` 时首次沿用 `prompt_text`，仅适用于该字段确实保存实际生成提示词的项目。选择 `video_prompt` 时不会退回静帧稿。逐镜模式 `prompt_mode=per_shot` 按 `prompt_field`、`prompt_source` 和 `prompt_shot` 复读同一份分镜 JSON。来源限清单同目录，名为 `视频段` 的目录还可引用上一级直接存放的 JSON。默认精确匹配镜号，只有显式 `--by-order` 才在未匹配时尝试以原清单 order 作为镜号。重复、歧义、缺匹配、已有记录冲突或路径越界时回填退出 2，保留原清单。

源稿改动后，先确认重出片段及正文，再用 `set --shot 镜号 --prompt 实际正文` 更新。逐镜哈希变更会转为待核，与源稿不符或同次要求定稿退出 3。另行审核后再定稿。原批次模式按整批同一哈希核对，旧来源备注不会被当作路径打开。原哈希算法沿用规范化文本的 SHA-256 前 12 位。

`qa_batch.py` 三种输出都核对清单。传 `--pattern` 时清单范围也要一致。清单损坏、文件漏列、重复登记、非定稿或同源检查失败退出 1。缺清单时仅提醒，报告的 `manifest_ok=null`，自动验收应同时确认 `ok` 和 `manifest_ok` 均为 true。旧 `--json` 的 stdout 保留接缝数组，清单诊断输出到 stderr。`--report-json` 返回 `seams`、`manifest_ok`、`ok`、`findings` 与 `summary`。接缝超阈与可疑转场须人工复核。输入不足或缺图像依赖退出 2，媒体检测异常退出 4。

### 退出码 `3` 的不同含义

| 位置 | 语义 | 正确动作 |
|---|---|---|
| `task_ledger.py submit` | 该镜已有运行中任务，拒绝重复提交 | **不要重试**（会重复计费）。先 `result` 或 `cancel`，确需重提加 `--force` |
| `task_ledger.py result/cancel` | 该镜已结束，拒绝重复回执和重复记账 | 先核对最近一次提交。未提交的镜号返回 2 |
| `task_ledger.py settle` | 尝试号没有对应的被替换在途任务，或已核销 | 先查 `recover`。当前任务仍用 `result` 或 `cancel` |
| 任一任务写入命令 | 请求号已用于其他操作、镜头或内容 | 核对原始请求。禁止换号绕过冲突或再次向平台发单 |
| `novel_index.py candidates` | 内部断言失败（输出混入创作词） | 属内部错误，上报不重试 |
| `concat_clips.py` | 待拼接段的参数与基准不一致，拒绝拼接 | **不要重试**。先统一生成参数重出该段，或加 `--reencode-mismatch` |

**共同点**：`3` 永不表示「临时故障，等等再试」。按可重试处理 `task_ledger` 那处会造成重复扣费。

### 退出码 `4`

拼接失败、写锁等待超时或账本写入异常时，先检查输入和磁盘，再核对实际记录。不要自动重提付费任务。

### 子命令、并发和数据一致性

- `impact_graph`、`novel_index`、`task_ledger`、`measure_ref`、`manifest`、`review_ledger`、`prompt_eval`、`generation_trace`、`blind_review` 与 `continuity` 无参时退出 2。
- `studio.py check --jobs N` 支持 1 到 8，默认 4，仅并发执行只读子检查。设为 1 时逐文件独立执行。并发模式下 `check_worker.py` 在每批最多 32 项的范围内复用检查进程。独立进程及每批均限时 180 秒。超时保留已完成的回执，当前项记 124，剩余项逐件复查。结果按计划顺序返回。JSON 与退出码矛盾记 4，父命令仍汇总所有结果。复刻项目由外部工作流审核，`--json` 返回 `skipped=true`、`ok=null` 和零项汇总，退出 0 不代表验收通过。
- `task_ledger.py recover --json` 提供当前任务的 `pending`、`pending_shots`、`tasks`，被在途重提替换的未核销尝试单列在 `superseded[]`。支持 `--unit`，`bad_lines` 始终统计整个文件。沿用 `submit` 返回的 `attempt` 传给 `result` 或 `cancel`。序号不符返回 3。带输入快照、请求号或同镜在途替换历史时必须传序号，缺少则返回 2。积分必须是非负有限数。
- 四种登记的 `--request-id` 按作品唯一，首位为 ASCII 字母或数字，后续可含点、下划线和短横线，总长 1 至 64。一次操作一个号，与平台或计划的 `--job-id` 分开。重试须保留原号和相同的业务字段，追踪任务还会重读原规格或原片确认摘要。新写返回 `appended=true, replayed=false`，重放返回 `appended=false, replayed=true` 和原始序号，均退出 0。重放不触发生成、不代表新的预算授权。无请求号时沿用原来的重复登记保护。
- 写入回执的 `--json` 提供 `ok`、`event` 和 `appended`，成功时另有 `unit`、`shot`、`attempt`、`replayed` 及适用的编号、费用和指纹。命令进入业务处理后拒绝写入时包含 `exit` 和 `error`。读写错误退出 4，`appended=null` 表示无法断定是否已写入。先恢复文件访问、核对账本和平台，再用原号重放本地登记。命令行语法错误由参数解析器退出 2，不保证输出 JSON。
- `task_ledger.py report --json` 保留 `spent`（成功积分）、`wasted`（失败积分）和 `waste_ratio`（失败/成功，成功为零时沿用 0）。`cancelled_credits` 单列取消后实际扣除的积分。`total_credits` 汇总成功、失败、取消三项，`waste_share` 表示失败积分占总消耗的比例。无费用取消用 `cancel`，已扣费用 `result --status cancelled --actual-credits 实耗`。按集统计 `by_unit[].retry_ratio`，分子为提交多次的不同镜头数，分母为该集有提交记录的镜头数。严格超过 10% 的集列入 `over_budget_units`。重复、过期或无对应提交的回执计入 `bad_lines`，不覆盖当前状态。
- `estimate_cost.py` 目录扫描会排除 history、废弃、云端密钥及派生目录。候选 JSON 读取失败或分镜结构损坏时退出 1，`--json` 输出 `ok=false` 和 `errors[]`，不出不完整的报价。非正时长、负数或非有限重试比例退出 2。
- `impact_graph.py build` 检出同集跨文件同镜号时使用 `集号/文件名/镜号` 区分并写入 `warnings`，视频段归属须核对。输入损坏导致构建失败时保留旧索引，需修复并重建后再使用。
- `settle --attempt N --status success|failed|cancelled --actual-credits 积分` 仅补旧尝试的费用。全局与各集的 `unsettled_superseded` 为剩余待核销次数，非零时汇总只有已知实耗。旧尝试保留 `status=superseded`，核销后另有 `settled_status`。失败与成功积分的比值溢出时 `waste_ratio=null`。含重复键、非有限数字、无法编码的字符串或费用累加溢出的坏行不会关闭任务。切勿让忽略请求号或不认识 `settle` 的旧版读写同一本账。
- `review_ledger.py gate` 逐集枚举，缺清单的集按视频段补查。账本含无法识别的行时需先核对。空清单、同批混用脚本版本不能通过 `manifest.py verify`，`set --shot` 只接受精确匹配或唯一前缀。
- `state_io.py` 是内部模块。任务、验收账本和分镜清单写入时在同目录保留 `.<文件名>.lock`，操作系统在进程关闭时释放锁。请勿在写入过程中移除锁文件。仅保证遵守该协议的本地写入者互斥，跨主机共享目录需要另行验证。

### 生成输入和评测

- `prompt_compiler.py compile 作品 --intent 意图.json --target 目标.json --json` 返回 `written`、`segments` 与 `spec_sha256`。指定 `--output` 且写后复核成功才会有 `input_sha256`。编译条件不满足时退出 1，用法、路径、同名输出或 JSON 错误退出 2。`written=true` 且 `ok=false` 表示写后复核失败，不能据此提交。
- `media_qc.py inspect 作品 --video 片段.mp4 --json` 读取 `signals`、`semantics.status` 和 `findings`。`--save` 提供本地 `page`、`report_id`。`verify --report-id` 校验保存的证据及输入，保留已有警告与失败。请求的检查无法完成、证据不符或报告过期均退出 1，参数解析错退出 2。`studio.py check --media-report` 只接受绑定当前任务的报告。详见[实片复核](media-qc.md)。

参数与完整示例见[生成与评测指南](generation-quality.md)。这些命令均不连接生成平台。

- `generation_trace.py preview 项目 --input-spec 规格 --json` 提供 `input_sha256`。用 `task_ledger.py submit` 传同一份 `--input-spec` 和可选的 `--expect-input-sha`。指纹改变、同镜降级、追踪账本冲突返回 3，不能自动重提。实际回执传 `--attempt N`，成功还需 `--artifact`，缺失返回 2。
- `generation_trace.py verify 项目 --json` 返回 `checked`、`skipped` 和 `findings`。输入或产物不符返回 1。加 `--require-trace` 时无任务或跳过旧镜也返回 1。`show 项目 --unit 集号 --shot 镜号 [--attempt N]` 可回看历史。仅在私密环境使用 `--include-content`。
- `review_ledger.py mark 项目 --shot 集号/镜号 --attempt N` 关联指定成功回执。`gate` 检查最新回执、对应审片和生成输入。未审、暂定、失败或输入不符均返回 1。审片记录齐备后才核对大文件，最终以 `ok` 为准。`R01` 无可审镜头，`R02` 审片缺口，`R03` 损坏或冲突行，`R04`、`G08` 和 `G09` 表示检查期间账本或已读取文件变化。仅单独调用 `gate` 且明确核实没有可审内容时才可选择 `--allow-empty`。
- `studio.py check 项目 --require-review --json` 将逐镜门禁并入检查，复用同一次任务核对。即使搭配 `--incremental`，门禁也会重跑。普通 `check` 不强制创作中途补审。复刻项目须走外部双轨审核，指定此选项退出 2。
- `prompt_eval.py run 样本 --json` 按 `by_split` 和 `by_rule` 输出误报漏报。标注不同返回 1，样本结构错误返回 2。`report 项目 --json` 输出 `attempts`、`revisions`、`by_symptom` 和 `metrics`，关联损坏时 `metrics=null` 并返回 1。没有真实样本会警告，退出 0 只说明报告计算完成。

### 改稿、盲评和模型检查

- `studio.py check 作品 --incremental --json` 在全量格式上增加 `cache`，内含 `hits`、`misses` 和 `bypassed`。仅显式选择该参数才允许写入本地摘要，默认仍做全量检查。
- `generation_trace.py preview` 默认选用 `--profile auto`，支持重复 `--symptom F19` 等参数。`show --profile auto` 读取相应审片结论。预检 `ok=false` 时退出 1，先核对 `findings`。未识别的版本只提示，不强制套用其他模型约束。
- `blind_review.py prepare 作品 --unit 集号 --shot 镜号 --attempts 1 2 --json` 返回 `pair` 和项目内 `page`。`vote` 接收 `--pair` 及 `--choice A|B|tie|both_bad`。重复投票或证据不符退出 3。`report` 有损坏对照时退出 1，未投不会揭示对应版本。
- `prompt_eval.py calibrate 作品 --holdout-unit 第2集 --json` 按整集留出。检查 `ok`、`failures`、`cases` 和 `by_split`，不得将缺样本的空表解读为零误报。详细示例见[实片复评](evaluation-workflow.md)。
- `continuity.py init 作品 --json` 创建模板会返回 `ready=false`。`check` 输出 `findings`、`intentional` 和 `summary.shots`。`history --entity prop.铜钥匙` 仍核对整账。`brief --unit 第1集 --shot 3` 仅在核对通过时给出 `brief`。`refresh` 需同样的集号与镜号以及 `--reviewed`，核对 `updated` 后重跑 `check`。数据异常、拒绝覆盖、查询无结果均退出 1，命令用法错退出 2。
- `task_ledger.py submit --strategy F19.contact` 须有 `--input-spec` 和单一有效编号，否则退出 2。缺同镜前次可追踪的成功回执时退出 3。`prompt_eval.py strategies` 的 `ok=true` 只保证存在可比对照。按 `strategies[].candidate` 找候选，按 `comparisons[].excluded_reason` 查排除项。
- `generation_trace.py preview/show --use-feedback` 的 `feedback.status` 区分 `unavailable`（没有可用证据）、`no_match`（没有同条件候选）和 `candidate`。独立核对候选中的 `holdout`。证据不足不会改变模型预检的退出码。

## 七、agent 调用推荐姿势

```bash
# 1. 想知道项目做到哪了
python scripts/studio.py status <项目> --json

# 2. 想一次跑完所有门禁并拿到结构化结果
python scripts/studio.py check <项目> --json
# -> 读 results[].findings[]，不要读 output

# 3. 只跑单个门禁
python scripts/validate_storyboard.py <分镜.json> --json
python scripts/check_script.py <剧本.md> --json
python scripts/check_refs.py <项目> --json

# 4. 改稿影响面
python scripts/impact_graph.py build <项目>
python scripts/impact_graph.py query <项目> --asset @角色名 --json

# 5. 技能本体是否规范（改完 SKILL.md / references 后必跑）
python scripts/check_skill.py --json
```

退出码判读模板：

```python
if rc == 0:
    proceed()
elif rc == 1:
    fix_from(findings)      # 有具体问题，改产物
elif rc == 2:
    check_args_or_paths()   # 调用姿势错，别改产物
elif rc == 3:
    resolve_precondition()  # 前置条件，别原样重试
else:
    escalate()              # 4 或其他，需人看
```
