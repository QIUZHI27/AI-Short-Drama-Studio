# 第九轮与第十二轮验收记录

2026-12-17，开发源基线 `bf95fc9` 及前八轮未提交改动。只处理跨镜连续性与实际审片反馈两项。保留旧项目兼容性，未增加依赖、调用生成平台或修改全局安装。

## 可以直接复验的结果

```bash
python scripts/studio.py check examples/continuity
python scripts/continuity.py history examples/continuity --entity prop.铜钥匙
python scripts/continuity.py brief examples/continuity --unit 第1集 --shot 3
python scripts/prompt_eval.py catalog --symptom F19
```

[两集八镜示例](../examples/continuity)中，林舟在第 1 集第 2 镜用右手提起铜钥匙，第 3 镜换至左手，第 4 镜插进锁孔。第 2 集第 1 镜承接左手，第 3 镜才松手。`brief` 从已登记事实整理动作与复查项。它只给写手和审片人提供依据，不登记“已检查”或“有缺陷”。

1. 在临时副本中，改第 2 集第 1 镜的入口和出口为右手。增量检查复用原有 4 个结果，连续性检查重新执行。`CT3` 给出第 1 集第 4 镜和第 2 集第 1 镜、`prop.铜钥匙.hand`、`left` 和 `right`。删除台账的旧项目按原范围检查，损坏台账会失败。
2. 临时改动单镜提示词时，`CS4` 标出待复核的镜头。`refresh --reviewed` 一次只更新一镜的来源。全账有冲突或来源过期时不给出写作要点。字段、作用范围、故意跳变与人工维护流程见[连续性指南](../references/continuity-log.md#按分镜核对状态)。
3. 策略目录覆盖 13 种症状、15 种改法。通过真实命令路径用临时文件模拟两次生成与审片。两镜各花 7 积分重试时，测试报告合计 14、每次有效修复 7。将第三镜留出，其失败只出现在留出报告及候选旁。开发组一镜改判失败后，候选撤下。数值是测试输入，未产生实际费用。
4. 复现并修正了两类误计。已标策略的两版都未审时，按未知口径另分组曾导致缺样本被忽略。现在相关组不能升格。换镜号、换种子、换路径复用同一旧稿与同内容参考素材也不能增加 `distinct_baselines`。候选须同时有两个以上不同镜头、两组以上不同原始输入，并满足[同条件复核规则](../references/evaluation-workflow.md#改词策略复核)。

## 实现与取舍

使用 [studio.py](../scripts/studio.py) 的布局识别、[state_io.py](../scripts/state_io.py) 的锁和原子写入、[generation_trace.py](../scripts/generation_trace.py) 的快照、[calibration.py](../scripts/calibration.py) 的留出与原片核对、[blind_review.py](../scripts/blind_review.py) 的偏好记录。策略编号在本次提交时单列，保留输入指纹原有语义。未标注的历史尝试只统计数量，不按文本相似性补标签。

下表链接固定到本次查阅的公开版本。提交日期为 UTC，只用来说明所查版本的时间。比较了本地兼容性、功能覆盖和引入运行环境的成本。Gitee 公开检索未获得可核对的同等实现，未据此推断平台上不存在其他方案。

| GitHub 项目与依据 | 提交日期 | 许可证 | 采用的做法与接入取舍 |
|---|---|---|---|
| [OpenTimelineIO](https://github.com/AcademySoftwareFoundation/OpenTimelineIO/blob/fc952d1749909d79824249453f9e65fa505562af/docs/tutorials/time-ranges.md) | 2026-12-15 | [Apache-2.0](https://github.com/AcademySoftwareFoundation/OpenTimelineIO/blob/fc952d1749909d79824249453f9e65fa505562af/LICENSE.txt) | 借鉴时间线与轨道组织方式。现有分镜已有剪辑顺序，逐镜回放不需要引入剪辑交换格式和额外运行库 |
| [ink](https://github.com/inkle/ink/blob/4011b8c0a01828c61dd2331613c1038a3a5f294b/Documentation/WritingWithInk.md) | 2026-11-16 | [MIT](https://github.com/inkle/ink/blob/4011b8c0a01828c61dd2331613c1038a3a5f294b/LICENSE.txt) | 借鉴叙事状态跟踪。按叙事线保持人物、持物状态，按场景隔离空间。不要求作者把剧本改写成另一种语言 |
| [DSPy](https://github.com/stanfordnlp/dspy/blob/f1b0fb5ce239916654423297555ea364bb83818e/docs/docs/learn/optimization/overview.md) | 2026-12-15 | [MIT](https://github.com/stanfordnlp/dspy/blob/f1b0fb5ce239916654423297555ea364bb83818e/LICENSE) | 借鉴先定义指标、按用途隔离数据再优化。沿用本地正式审片与整集留出，避免为评测引入模型服务 |
| [GEPA](https://github.com/gepa-ai/gepa/blob/a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47/README.md) | 2026-12-09 | [MIT](https://github.com/gepa-ai/gepa/blob/a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47/LICENSE) | 借鉴结合具体反馈修改文本并比较多项目标。并列展示修复、反例、偏好和积分。自动搜索需要生成预算与可校准的评价器，本轮保留人工选择 |

## 本地验收

| 检查 | 结果 |
|---|---|
| `python -m unittest discover -s tests -q` | 225 项通过，较前轮多 45 项。连续性与集成 28 项，策略证据与命令流程 17 项 |
| CI 清单 | 43 个脚本自检均退出 0。原版媒体自检只使用临时合成片。未提供实拍样本，`check_seams` 跳过实景抽帧 |
| 工作室 | 新示例 5/5，台账 8 镜 0 冲突。两份中文分镜各一条 C3 提示，跳过英文词数检查。旧示例 3/3，C11 迁移前后符合预期 |
| 评测与契约 | 40/40 合成稿、88/88 触发话术、21 个无参退出码、26 处 JSON 调用通过。技能索引与文档体检通过 |
| 输入追踪回归 | 同名参考替换、参考顺序变动、单镜正文漂移均报对应字段，恢复后无异常 |
| 代码检查 | 新增模块与测试的 Ruff 检查通过。与 Git 基线对比，已跟踪的改动脚本没有新增 Ruff 规则告警，保留原有告警。`git diff --check` 通过 |

## 证据边界

当前仓库没有可用于测量真实效果的正式审片和盲评记录。测试使用合成分镜、临时字节文件与人工构造的审片事件，只能验证追溯、筛选、拒绝条件和计算。未测得真实穿帮率、实际修复率或成本降幅。新台账按已登记字段核对，每只手只记录一项关键持物。没有 JSON 分镜时可手工建账，无法验证 Markdown 表格的改动。相似但不完全相同的素材、语义上同时修改多个变量的改稿，仍需人工辨别。
