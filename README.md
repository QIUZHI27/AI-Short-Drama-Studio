# AI 短剧 / 短视频工作室

[![selftest](https://github.com/QIUZHI27/AI-Short-Drama-Studio/actions/workflows/selftest.yml/badge.svg)](https://github.com/QIUZHI27/AI-Short-Drama-Studio/actions/workflows/selftest.yml)

一个 Agent Skill：把剧本做成片，也把别人的片拆成规格。

- **正着做** — 想法 / 梗概 / 剧本 / 小说 → 概念、剧本、资产、分镜、提示词、出片、发布。十个阶段各自独立，从任意一段进入。
- **反着拆** — 一条视频 → 逐镜规格 + 可复用提示词。四段流水线：切分 / 取证 / 理解 / 契约。

两条链路互补：拆出规格，再做成自己的片。

---

## 项目内 Agent 入口

项目技能位于 .agents/skills/studio-router/，通过 AGENTS.md 指向本仓工作室。无需更新用户目录的其他技能。以下命令只读，原话作为单独参数传入。

    python scripts/studio.py route "这本小说改成24集，每集45秒" --root "作品/星河"
    python scripts/studio.py route "不要复刻，写一条30秒口播"
    python scripts/studio.py route "照原片复刻，只写提示词"
    python scripts/studio.py route "回到第1集第2场改台词" --root examples/demo-v3

返回 JSON。route 给出形态、阶段和技能，已有作品返回 status 参数列表，新作品按需提供 init_if_requested。skip 跳过制作。clarify 返回退出码 2 并说明缺项或冲突。Agent 根据上下文复核，按实际需求执行下一步。规则匹配无法覆盖所有自然语言。回归测试用 python -m unittest discover -s tests。

换人复刻由 viggle-first-pass-automation 的 swap_project.py init 建档，需原片和 1–6 张参考图。确认映射后 mapping → cut，用户核对后 accept-cuts。独立切镜调用 shot-cut-calibrator，复刻提示词调用 viggle-remake-prompt。studio.py init --form replica 仅展示帮助。

## 三种形态

说需求就行，不用手动选形态——已有项目优先读 studio.json，缺配置时按目录识别，三套骨架零重名。

| 形态 | 骨架 | 说哪些话会触发 |
|---|---|---|
| **短剧**（默认） | 11 目录 + `第N集/`，逐集解锁 | 「做一部多集短剧，角色要跨集延续」<br>「这本小说改成 24 集」<br>「回到第 3 集第 8 场改，别重做下游」 |
| **短视频** | 独立 6 目录，单条 ≤60s | 「就做一条 60 秒以内的短视频」<br>「写一条带钩子的竖屏短片脚本」<br>「短视频拍完还要准备什么才能发」 |
| **视频复刻** | 九目录（`00_输入` … `08_云端AI key`） | 「把这条视频里的人换成我的人物，运镜保留」<br>「照这条片子复刻一版」 |

### 骨架对照

```
短剧（11 目录）                          短视频（6 目录）
01_原始素材投放区/  02_项目文档/          01_资产/
03_故事/第N集/      04_剧本/第N集/        02_项目/
05_资产/            06_表演/第N集/        03_脚本/          ← 脚本.md 含分镜表
07_分镜/第N集/{视频段,成片,审核,废弃}/     04_分镜/{视频段,成片,审核,废弃}/
08_提示词/第N集/    09_场景板/            05_发布/
10_发布/            11_云端AI key/        06_云端AI key/

视频复刻（九目录，外部技能建立）
00_输入/ 01_切片/ 02_提示词/ 03_一采/ 04_审核/ 05_任务记录/ 06_二采/ 07_人物替换/ 08_云端AI key/
```

形态判别顺序：`00_输入`+`project.json` → 复刻；`03_脚本`+`04_分镜` → 短视频；`03_故事` 或 `04_剧本` → 短剧。

短视频扩成系列要新建短剧项目搬内容，不能原地升级——这是完全隔离的代价。旧短视频项目跑 `python scripts/migrate_short_layout.py <目录> --apply` 迁到新骨架（移动非删除、逐条哈希对账、幂等、冲突停手）。

Key 文件：短剧 `11_云端AI key/` 与短视频 `06_云端AI key/` 各建四个空文件，与复刻的 `08_云端AI key/` 同名。已存在不覆盖，`api_key_*.txt` 已进 `.gitignore`，Key 值不写入任何入库文件。

## 十段路由

| # | 阶段 | 产物 | 门禁 |
|---|---|---|---|
| 01 | 概念锚定 | `03_故事/synopsis.md` | 一句话故事能复述且带得出代价 |
| 02 | 角色圣经 | `03_故事/characters.md` | 三维表齐，无同型人物 |
| 03 | 世界观（可选） | `03_故事/worldbuilding.md` | 限制真拦住过主角 |
| 04 | 分场大纲 | `03_故事/第N集/treatment.md` | 每场有转折，无纯解说场 |
| 05 | 剧本融合 | `04_剧本/第N集/剧本.md` | `check_script.py` 无错误 |
| 06 | 资产与场景板 | `05_资产/`、`09_场景板/` | `check_refs.py` 无断链 |
| 07 | 表演层（可选） | `06_表演/第N集/acting-vNN.md` | 五支柱自检 |
| 08 | 分镜与提示词 | `07_分镜/`、`08_提示词/` | `validate_storyboard.py` PASS |
| 09 | 出片与台账 | `07_分镜/*/视频段/` | `ledger_check.py` 通过 + 双轨审核就绪 |
| 10 | 后期与发布 | `10_发布/` 成片 + 发布包 | `qa_batch.py` 通过，真看过 |

04 分场、05 剧本、07 表演、08 分镜、09 出片按集分摊；其余全剧一份。短视频形态没有独立的故事/表演/提示词层——概念与角色写进 `02_项目/`，表演并进 `03_脚本/`，提示词直接写在脚本的分镜表里。

**双轨审核**（09 段）：只看整片会漏单镜局部崩坏，只看逐段会漏段间接缝。`dual_review.py` 出静态页把两轨并到一起——轨一整片（段间接缝/节奏/色温/人物大小/音轨连续/总时长）+ 轨二逐段（崩脸/动作/道具手部/口型）。两轨都有片才算就绪。

### 四种入口

| 模式 | 怎么说 | 行为 |
|---|---|---|
| 全流程 | 「从零做一部 60 秒竖屏悬疑」 | 01→10，每段停下等确认 |
| 单阶段 | 「只做分镜」 | 直接进，不补前序 |
| 接力 | 「以我上传的剧本为准」 | 登记权威输入，从资料能支持处进入 |
| 修订 | 「回到第 8 场改，别重做下游」 | 旧版进 `history/`，只标下游过期 |

## 复刻七步

复刻不在本仓执行：切镜归 `shot-cut-calibrator`、一采/二采归 `viggle-first-pass-automation`、提示词归 `viggle-remake-prompt`。本仓只提供 `studio.py status` 的七步进度识别。

| 步 | 做什么 | 命令 |
|---|---|---|
| 1 | 切镜 | `shot_cut.py analyze --video <源片> --out <项目>/01_切片` |
| 2a | 角色映射（**必须问用户**「哪张图换画面里谁」） | `swap_project.py mapping ... --user-confirmation "<用户原话>"` |
| 2b | 六段式英文提示词 | `swap_project.py prompt --clip N --file <稿> --references 1` |
| 3 | 一采 | `swap_project.py run --project <目录>` |
| 4 | 一采接缝 | `swap_project.py stage1-assemble --project <目录> --apply` |
| 5 | 双轨审核（整片 + 逐片） | 看 `04_审核/双轨审核.html`，再 `swap_project.py review --decision approve` |
| 6 | 二采 | `swap_project.py stage2-local --project <目录> --apply` |
| 7 | 二采接缝 | `swap_project.py stage2-local --project <目录> --assemble-only` |

**第 2a 步与第 5 步的确认不能代劳**：映射确认与审核结论必须来自用户。

## 常用命令

```bash
python scripts/studio.py init <目录> --episodes 24                    # 建短剧项目
python scripts/studio.py init <目录> --form short --target 60         # 建短视频项目
python scripts/studio.py status <目录>                                # 扫盘出进度、焦点段、改稿提示
python scripts/studio.py check  <目录>                                # 跑全部门禁
python scripts/dual_review.py  <分镜目录>                             # 双轨审核页；多集加 --all
python scripts/ledger_check.py <分镜目录>                             # 账本机检（段门禁/版本链/首帧）
python scripts/concat_clips.py <视频段目录> --apply                   # 拼接（只拼已审核采用的段）
python scripts/impact_graph.py query <目录> --asset @顾寒              # 改这个角色要重出哪些段
```

完整命令见各脚本头部 docstring，全部支持 `--selftest`。所有 `--json` 输出强制 UTF-8，Windows 下可直接管道解析。

## 安装

目录名必须与技能 `name` 一致（`ai-short-drama-studio`）：

```bash
git clone https://github.com/QIUZHI27/AI-Short-Drama-Studio.git ~/.agents/skills/ai-short-drama-studio
```

Windows PowerShell 用 `$env:USERPROFILE\.agents\skills\ai-short-drama-studio`。也可克隆到任意位置再复制进技能扫描目录（`~/.agents/skills/`、`~/.claude/skills/`）。技能本体无运行时依赖；脚本按需另装（见「依赖」）。

装好后说「从零开始做一部短剧」或「只做这三条的分镜」即可。

---

## 反着拆：四段流水线

把已有视频拆成可复用的分镜规格。**确定性归脚本，感知归 agent**——脚本从不猜语义。

| 段 | 脚本 | 做什么 |
|---|---|---|
| 01 切分 | `rv_split.py` | 双引擎切点检测（PySceneDetect / ffmpeg） |
| 02 取证 | `rv_evidence.py` | 每镜三帧、接触表、音轨、字幕、黑场静音 |
| 03 理解 | `rv_spec.py` | 生成看图任务单，语义字段留空待填 |
| 04 契约 | `rv_compile.py` | 校验 spec 后编译分镜表与提示词包 |

```bash
python tools/rv_pipeline.py <视频>          # 跑到 03 停，交任务单
# agent 看证据帧填 spec.json
python tools/rv_compile.py <产物目录> --check
```

留空的语义字段不填，04 段会拦——猜错会一路流到成片。

---

## 仓库结构

```
SKILL.md             技能本体（十段路由 + 三形态 + 触发示例）
references/          30 篇工艺文档（运镜、画风、表情、分镜图、审查规则…）
scripts/             39 个脚本，全部带 --selftest
tools/               20 个生产线工具（rv_* 反推 / biz_* 工艺线），非技能本体
workflows/           4 个 ComfyUI 工作流副本 + 出处与模型依赖（只读，非执行器）
examples/            demo-v3（七目录布局示例）
```

`scripts/` 与 `tools/` 是两套东西：前者随技能发布、覆盖十段；后者是真实产线沉淀，独立调用。同名脚本实现不同（如 `check_script.py` 查剧本、`biz_check_script.py` 查分镜脚本句法），`biz_` 前缀即此意。

### 依赖

脚本按需装，不是必需：

```bash
pip install pillow numpy python-docx    # make_grid / check_seams / measure_ref / style_code_blocks
pip install scenedetect                 # rv_* 默认切点引擎（未装可用 --engine ffmpeg）
```

`ffmpeg` / `ffprobe` 用于接缝量化、切分、拼接、反推取证。

## 自检

```bash
for s in scripts/*.py; do python "$s" --selftest || echo "FAIL $s"; done
```

CI 在推送到 main 和 PR 时跑六步：39 脚本 selftest / 技能体检 / 触发评测 / CLI 契约 / 示例端到端 / 分镜迁移往返。

## 许可证

MIT
