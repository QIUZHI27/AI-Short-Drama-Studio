# 从打开作品到交接成片

开发基线为 `14a13b7`。下面的场景用临时作品验证，描述的是工作流行为，没有真实用户耗时或转化率数据。

## 四轮改动

| 创作者的问题 | 原来会发生什么 | 现在如何处理 |
|---|---|---|
| “做十二集”“做三十秒”“只查漏审” | 集数可能被重复追问，时长可能回落到 60 秒，查询也会进入创作阶段 | 解析明确的数量和时长。范围不明确时先确认。查询返回只读命令。重复建档读取原配置，旧布局保留原目录 |
| “上次做到哪了” | 项目汇总会掩盖不同集的进度，已有成片也可能回到概念 | 先查待回执和旧任务，再接续已开工的集。可用 `status --episode N` 指定一集。改稿时间按集比较 |
| “先修哪一处” | 成功检查淹没失败，模板说明会被当成剧本，断链位置在一长串文字中 | `check --brief` 优先显示失败文件、规则与复查命令。引用问题带文件和行号。单集检查保留共用检查，定稿验收始终覆盖全项目 |
| “怎么交给同事看” | 复刻看板读取十段字段时报错，制作中的文件容易被当作已验收 | 十段和七步分别展示。离线筛选待修与制作状态。同类问题合并并列出位置。未检查、已检查、待实审和发布授权分别展示 |

## 参考与取舍

先核对本仓的 `studio.py`、任务台账、审片门禁、原子写入和现有看板，再核对以下项目。链接固定到本轮查阅的提交。各仓库在调研时均未归档，GitHub 仓库元数据所示最近推送均在 2026 年 12 月。仅参考使用方式，保留本仓标准库、离线运行和外部执行器边界，没有复制外部实现或引入依赖。

| GitHub 项目和观察位置 | 采用的做法 | 兼容性和成本 |
|---|---|---|
| [Kitsu 分集统计与镜头入口](https://github.com/cgwire/kitsu/blob/ddfc7050d2f90e1a841c275bb4b5d1b604598621/src/components/lists/EpisodeStatsList.vue#L95-L121)，AGPL-3.0 | 从集级状态定位到要接手的稿件或镜头 | 保留本地目录与集号，不部署协作服务器和前端 |
| [火宝短剧的任务状态分组](https://github.com/chatfire-AI/huobao-drama/blob/89f6571ecd8f439a2b33c14a77548eeb408f1932/frontend/app/components/episode/EpisodeTaskDrawer.vue#L16-L25)，[许可文件](https://github.com/chatfire-AI/huobao-drama/blob/89f6571ecd8f439a2b33c14a77548eeb408f1932/LICENSE) 标明 CC BY-NC-SA 4.0 | 让创作者看到在途任务和需处理的问题 | 直接读取已有台账，不接入远端队列、模型或计费服务 |
| [GitHub CLI 的当前分支与待评审分组](https://github.com/cli/cli/blob/0c8853fe5d5b5ec65e967daaf026b1f8ea130771/pkg/cmd/pr/status/status.go#L182-L214)，MIT | 先给与当前工作有关的事项，再按需看全量 | 复用现有 CLI 和 JSON，命令按参数数组传递，避免要求固定工作目录 |
| [pytest-html 的结果筛选](https://github.com/pytest-dev/pytest-html/blob/dd163c5408bc76933379aa4b96949a82fdda79c8/docs/user_guide.rst#L287-L296)与[自包含报告](https://github.com/pytest-dev/pytest-html/blob/dd163c5408bc76933379aa4b96949a82fdda79c8/docs/user_guide.rst#L36-L47)，MPL-2.0 | 离线快照、按工作状态筛选、保留失败报告 | 用原生单选项和 CSS 实现筛选，页面不执行脚本 |

也检索了 [Gitee 视频分镜专题](https://gitee.com/explore/topic/%E8%A7%86%E9%A2%91%E5%88%86%E9%95%9C)和[短剧专题](https://gitee.com/explore/topic/%E7%9F%AD%E5%89%A7)。本轮只用作候选发现，未将未核实的镜像版本或授权作为实现依据。

## 复查方式

从仓库根目录运行以下命令。

```bash
python -m unittest discover -s tests -p test_studio_flow.py -v
python scripts/studio.py status examples/demo-v3 --brief
python scripts/studio.py check examples/demo-v3 --episode 1 --brief
python scripts/studio.py board examples/demo-v3 --check --out out/demo-board.html
```

- 示例应显示分镜检查入口，3 项通过，保留 C3 和 C11 提醒。没有实审记录时，使用 `--require-review` 必须提示缺口。
- 在隔离作品中保留两份空白剧本并补齐另一集。用 `board --check` 应能得到退出码 1 和可打开的看板。选中“待修”只显示两集，修好后重跑更新。用键盘切换筛选，打印时应出现全部剧集。
- 复制旧工程后再试 `init`，不应生成平行的新目录树。损坏单集账本时，其余集的统计仍应可读。损坏项目配置时应停止并指出配置文件。
- 复刻只有文件和记录层面的进度。切片确认、整片和逐片审核仍由用户在外部技能中完成。批次指针存在时不统计旧批次，当前片段的重试不会重复计数。
- 看板只在运行命令时生成。分享前仍需核对片名、相对文件名和成本信息。覆盖保护、输出位置和退出码见[命令契约](../references/cli-contract.md)。
