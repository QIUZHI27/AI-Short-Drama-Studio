<h1 align="center">AI 短剧与短视频工作室</h1>

<p align="center">让 Agent 把小说改成分集剧本，把一场戏拆成逐镜提示词。也可以只改一句台词。</p>

<p align="center">
  <a href="https://github.com/QIUZHI27/AI-Short-Drama-Studio/releases/latest"><strong>下载技能</strong></a> ·
  <a href="https://github.com/QIUZHI27/AI-Short-Drama-Studio/tree/main/examples/demo-v3">示例项目</a> ·
  <a href="SKILL.md">使用手册</a> ·
  <a href="LICENSE">MIT</a>
</p>

## 一场戏，九个镜头

> 顾寒冒雨走入破败茶棚，将长剑横放在朽木桌上。刀疤从暗处现身，两人对峙。

《雨夜茶棚》的[剧本](https://github.com/QIUZHI27/AI-Short-Drama-Studio/blob/main/examples/demo-v3/04_剧本/第1集/剧本.md)写到「两人对峙」就收场了。[分镜表](https://github.com/QIUZHI27/AI-Short-Drama-Studio/blob/main/examples/demo-v3/07_分镜/第1集/sb.json)里，第 6 镜让油灯在两人之间摇曳，第 7 镜切到顾寒按上剑柄的手，第 9 镜退到雨中，只留下窗内的两道剪影。

## 试试这样说

| 创作方向 | 发给 Agent 的需求 |
| --- | --- |
| **短剧** | 把这段小说改成 6 集短剧，先给我分集大纲。 |
| **短视频**（≤60 秒） | 把茶棚对峙写成 30 秒短视频脚本，列出每一镜的画面和声音。 |
| **视频复刻** | 保留原片运镜，把顾寒换成参考图里的人。 |

**已有作品？** 给出作品目录，Agent 会先查看进度。改稿时可以指定某集某场，查看哪些镜头受影响。出片后，看整片检查接缝，逐段核对动作和表情。

**复刻需要额外技能。** 工作室跟踪七步进度。切镜、写提示词和换人生成分别需要 `shot-cut-calibrator`、`viggle-remake-prompt` 和 `viggle-first-pass-automation`。

## 安装技能

1. 从[最新版本](https://github.com/QIUZHI27/AI-Short-Drama-Studio/releases/latest) 下载 `ai-short-drama-studio-v*.zip`。
2. 解压后，将整个 `ai-short-drama-studio` 文件夹放进宿主的技能目录，例如 `~/.agents/skills/`。
3. 在支持 Agent Skills 的工具中打开作品目录，带上原文或素材，告诉 Agent 想先做哪一步。

## 本地试跑

用 Python 3.12 检查《雨夜茶棚》，无需模型或 API 密钥。示例项目随源码提供。

```bash
git clone https://github.com/QIUZHI27/AI-Short-Drama-Studio.git
cd AI-Short-Drama-Studio
python scripts/studio.py status examples/demo-v3
python scripts/studio.py check examples/demo-v3
```

`status` 显示制作进度和下一步。`check` 核对分镜、素材引用和剧本，示例应显示 **全部通过（3 项）**。

---

[制作流程](references/stage-router.md) · [短视频指南](references/short-video-studio.md) · [命令行接口](references/cli-contract.md) · [视频反推工具](tools/README.md) · [ComfyUI 工作流](workflows/README.md)
