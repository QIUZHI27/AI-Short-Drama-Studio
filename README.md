# AI 短剧 · 短视频 · 视频复刻工作室

[![selftest](https://github.com/QIUZHI27/AI-Short-Drama-Studio/actions/workflows/selftest.yml/badge.svg)](https://github.com/QIUZHI27/AI-Short-Drama-Studio/actions/workflows/selftest.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

用自然语言告诉 Agent 想做什么。工作室结合需求和已有作品目录，推荐制作形态、当前阶段和对应技能。可以从小说改编开始，也可以只改一场戏、写一组分镜，或从原片拆出可复用的镜头规格。

[快速开始](#快速开始) · [需求分流](#需求分流) · [项目目录](#项目目录) · [十段路由](#十段路由) · [复刻七步](#复刻七步) · [自检](#自检)

| 想做什么 | 可以直接这样说 | 工作室如何处理 |
|---|---|---|
| **短剧** | 这本小说改成 24 集，每集 45 秒。 | 按集组织剧本、表演、分镜和出片。每集再短也按多集项目处理。 |
| **短视频** | 参考原片的节奏，不要复刻，只写一条 30 秒口播。 | 按单条 ≤60 秒安排脚本与时长预算，分镜和提示词写进脚本。 |
| **视频复刻** | 把原片里的人换成我的角色，运镜保留。 | 定位换人技能，核对原片与参考图，按七步跟踪进度。 |

## 快速开始

只安装技能时，可在 [GitHub Releases](https://github.com/QIUZHI27/AI-Short-Drama-Studio/releases/latest) 下载技能 ZIP，将其中的 `ai-short-drama-studio` 目录放入宿主的 `skills` 目录。示例项目和测试保留在源码仓库，复刻依赖需另行安装。

在项目根目录使用 Python 运行下面的命令。示例使用 Python 3.12，只读取仓库自带的演示项目，无需模型或 API Key。

```bash
git clone https://github.com/QIUZHI27/AI-Short-Drama-Studio.git
cd AI-Short-Drama-Studio
python scripts/studio.py route "回到第1集第2场改台词" --root examples/demo-v3
python scripts/studio.py status examples/demo-v3 --json
```

第一条 Python 命令应返回 `form=drama`、`mode=revise` 和 `stage=script`。第二条扫描实际文件，列出十个阶段的进度和建议下一步。

**在 Codex 项目中使用**　打开仓库根目录。[AGENTS.md](https://github.com/QIUZHI27/AI-Short-Drama-Studio/blob/v4.1.0/AGENTS.md) 直接指向唯一内置技能 [ai-short-drama-studio](SKILL.md)，由工作室识别需求并按需调用脚本。续作时告诉 Agent 作品目录，或从当前对话中沿用已确认的路径。

**作为独立技能安装**　将仓库克隆到宿主扫描的技能目录，文件夹名使用 `ai-short-drama-studio`。例如在支持 `~/.agents/skills/` 的环境中运行以下命令。

```bash
git clone https://github.com/QIUZHI27/AI-Short-Drama-Studio.git "$HOME/.agents/skills/ai-short-drama-studio"
```

独立安装后从技能目录运行示例。视频处理依赖见[依赖](#依赖)，人物替换另需[复刻执行器](#复刻七步)。

## 需求分流

`route` 只读分析用户原话。新需求可省略 `--root`，续作时传入作品目录。以下示例不会创建目录、修改剧本或提交生成任务。

```bash
python scripts/studio.py route "小说改成24集，每集45秒" --root "作品/星河"
python scripts/studio.py route "不要复刻，只写一条30秒口播"
python scripts/studio.py route "照原片复刻，只写提示词"
python scripts/studio.py route "只做分镜"
```

| JSON 中的 `action` | 退出码 | Agent 下一步 |
|---|---:|---|
| `route` | 0 | 核对 `form`、`stage` 和 `skill`。续作先执行 `status` 参数列表。仅在需要新建作品时使用 `init_if_requested`。 |
| `clarify` | 2 | 按 `reason` 补问缺项或核对冲突。例如只说“只做分镜”且没有作品上下文时，需要先确认形态。 |
| `skip` | 0 | 跳过制作流程，处理安装、代码维护等其他需求。 |

分流使用规则匹配。Agent 还需结合上下文判断材料是参考还是交付目标，并在调用后核对退出码和产物。完整案例见[路由回归测试](https://github.com/QIUZHI27/AI-Short-Drama-Studio/blob/v4.1.0/tests/test_route.py)。

## 项目目录

短剧有 11 个顶层目录，短视频有 6 个。复刻项目由外部技能管理，以下列出主要工作目录。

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

已有项目优先读取 `studio.json`。缺少配置时，按目录识别形态。`00_输入` 配合 `project.json` 或 `01_切片` → 复刻；`03_脚本`+`04_分镜` → 短视频；`03_故事` 或 `04_剧本` → 短剧。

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

本仓提供需求分流和 `studio.py status` 七步进度视图。执行器需单独安装。`studio.py init --form replica` 只显示引导，不会创建换人项目。

- **只拆镜头**，调用 `shot-cut-calibrator` 的 `shot_cut.py analyze`。
- **只写复刻提示词**，读取 `viggle-remake-prompt`，根据原片或已切好的片段编写提示词。
- **完整换人项目**，使用 `viggle-first-pass-automation` 的 `swap_project.py`。先用 `init` 登记源视频和 1–6 张参考图，向用户核实每张图替换谁，再用 `mapping` 记录确认。已有项目先用 `status` 恢复进度。

| 步骤 | 工作内容 | 对应操作 |
|---|---|---|
| 1 | 切镜 | 映射完成后运行 `cut`。用户核对切片预览后，用 `accept-cuts` 登记确认。 |
| 2 | 提示词 | 用 `viggle-remake-prompt` 逐段编写，再用 `prompt` 登记。 |
| 3 | 一采 | 确认生成范围与费用后，用 `run` 生成第一轮片段。 |
| 4 | 一采接缝 | 用 `stage1-assemble` 拼接整片。 |
| 5 | 双轨审核 | 查看 `04_审核/双轨审核.html` 中的整片与逐段素材，用 `review` 记录真实结论。 |
| 6 | 二采 | 对审核通过的片段执行第二轮处理，本地入口为 `stage2-local`。 |
| 7 | 二采接缝 | 用 `stage2-local --assemble-only` 组装成片。 |

本表列出外部子命令。具体参数以已安装执行器的 `--help` 为准。角色映射、切片确认和审核结论均需来自用户。生成预览页不代表审核通过。

## 常用命令

```bash
python scripts/studio.py init <目录> --episodes 24                    # 建短剧项目
python scripts/studio.py init <目录> --form short --target 60         # 建短视频项目
python scripts/studio.py status <目录>                                # 扫盘出进度、焦点段、改稿提示
python scripts/studio.py check <目录> --jobs 4 --json                 # 并发只读检查，设为 1 可串行
python scripts/task_ledger.py recover <目录> --json                  # 只读查询未回执任务
python scripts/dual_review.py  <分镜目录>                             # 双轨审核页；多集加 --all
python scripts/ledger_check.py <分镜目录>                             # 账本机检（段门禁/版本链/首帧）
python scripts/concat_clips.py <视频段目录> --apply                   # 拼接（只拼已审核采用的段）
python scripts/impact_graph.py query <目录> --asset @顾寒              # 改这个角色要重出哪些段
```

多集检查默认使用 4 路并发。相同进程可依次处理多份剧本、分镜和提示词，检查结果按原计划顺序返回。需要逐文件独立排查时使用 `--jobs 1`。自动化读取结果前请核对[退出码及 JSON 契约](references/cli-contract.md)。

本地可用 `python tests/benchmark_checks.py --episodes 24 --runs 5` 对比串行与并发。脚本在临时目录复制演示项目，预热后交替运行两组命令，确认完整报告一致才输出耗时中位数。加 `--baseline <可信旧版的studio.py路径>` 可在相同并发数下对比两个版本。

完整命令见各 CLI 脚本头部说明，全部支持 `--selftest`。所有 `--json` 输出强制 UTF-8，Windows 下可直接管道解析。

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
AGENTS.md            项目级 Agent 入口
tests/               自然语言分流与项目续作测试
SKILL.md             技能本体（十段路由 + 三形态 + 触发示例）
references/          30 篇工艺文档（运镜、画风、表情、分镜图、审查规则…）
scripts/             39 个命令行脚本（支持 --selftest），另有 state_io.py、check_worker.py 两个内部模块
tools/               21 个 Python 文件（rv_* 反推 / biz_* 工艺线），非技能本体
workflows/           4 个 ComfyUI 工作流副本 + 出处与模型依赖（只读，非执行器）
examples/            demo-v3（短剧示例）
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
python -m unittest discover -s tests
python scripts/check_skill.py
python scripts/run_trigger_eval.py
python scripts/check_contract.py
python scripts/studio.py check examples/demo-v3
```

[持续集成](https://github.com/QIUZHI27/AI-Short-Drama-Studio/blob/v4.1.0/.github/workflows/selftest.yml) 在推送到 main 和提交 PR 时运行 39 个脚本自检、路由和后端回归、技能体检、离线触发话术检查、CLI 契约检查、示例项目验证和分镜迁移往返测试。离线触发检查只验证话术与技能描述的一致性，实际选技还取决于宿主和模型。

## 许可证

MIT
