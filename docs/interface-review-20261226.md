# 工作室离线界面与交互验收

2026-12-26 · 基于 v4.5.0 · [看板设计规格](design-specs/studio-board.md) · [审片操作](../references/segment-review.md#五双轨审核重要)

## 界面范围

使用者从命令行生成 HTML，再在本机打开。看板用于判断下一步，审片页用于看素材和做选择。界面不需要服务器、网络字体、第三方播放器或打包工具。没有引入前端运行时依赖。复刻项目的制作与审核仍使用外部技能。

| 轮次 | 原来的问题 | 改动与验收动作 |
|---|---|---|
| 1 · 看板 | 同一条错误涉及多集，找到原因后还要在表里再找集号 | 页首到修复建议、建议到集号、集号到原因都有链接。筛选外的剧集只临时展示。取消定位后保留筛选。超过八集提供直达目录，打印时恢复全表 |
| 2 · 双轨 | 旧页面会把同级媒体目录的路径退化为纯文件名，段号会拼上版号。每个片段还会创建一个播放器 | 相对实际输出目录生成链接，单页一个播放器。按集、段和版本核对账本，冲突时不给通过标记。核对五个文件的切换、临时勾选、重载与返回总入口 |
| 3 · 盲评 | 两侧进度和声音难以对照，选好偏好后容易漏传参数 | 共享进度、速度、单侧声音与上下布局。偏好只生成参数。验证复制被拒后能手动复制，晚到的结果不能改写新选择 |
| 4 · 实片和带货 | 跳转前就显示成功，观察框可能留在别的画面。快切可能沿用上一镜终点 | 原片确认定位后更新状态。按实际视频显示区绘制观察框，移开即隐藏。单镜播放可切整片，筛选报价、主张后仍可定位当前镜 |
| 5 · 兼容与可访问性 | 页面属于证据包，直接改模板会让已有报告无法复验 | 保留 v4.5.0 的固定模板，按报告或收据选择。复测新旧模板替换、单字节改动、窄屏、原生控件、键盘和禁脚本状态 |

## GitHub 参考与取舍

下表固定到检查过的源码。五个仓库在调研时均未归档。日期为仓库最近推送日期，不等同于默认分支的提交日期。应用的是交互方法，未复制第三方实现。

| 参考 | 维护与许可 | 本项目取舍 |
|---|---|---|
| [GOV.UK Frontend 任务列表](https://github.com/alphagov/govuk-frontend/blob/62070ee7343e6b35f3cca7d8bc3524a12fa6219a/packages/govuk-frontend/src/govuk/components/task-list/template.njk#L7-L31) | 2026-12-23 · MIT | 用文字说明任务、进度与状态，提供描述关系和键盘跳转。保留现有表格和原生链接，无需接入 Nunjucks |
| [Media Chrome 按键处理](https://github.com/muxinc/media-chrome/blob/fb04cf2db4d1fea49eacf52d4e4ebb4668309e68/src/js/media-controller.ts#L716-L734)与[倍速选项](https://github.com/muxinc/media-chrome/blob/fb04cf2db4d1fea49eacf52d4e4ebb4668309e68/src/js/media-playback-rate-button.ts#L129-L142) | 2026-12-15 · MIT | 保留播放器与表单自己的按键，辅助快捷键只在页面空白焦点生效。原生选择框即可满足固定倍速，省去组件运行时 |
| [LosslessCut 片段列表](https://github.com/mifi/lossless-cut/blob/89a3d70d40ef6deaae8b7e72c283917b2289374e/src/renderer/src/SegmentList.tsx#L540-L548) | 2026-12-16 · GPL-2.0 | 选片时维持当前项可见，播放器按需换源。保留可搜索、可打印的本地链接，未引入 Electron、React 或虚拟列表 |
| [Peaks.js 时间点处理](https://github.com/bbc/peaks.js/blob/15af1586a96c39e7fe452c80c5cea019ea071c85/src/cue-emitter.js#L235-L253) | 2026-12-09 · LGPL-3.0，默认分支检查点为 2025-11-08 | 播放和拖动后重新核对当前区间。项目只需要时间与观察区，无需生成波形 |
| [Video Splitview 对照操作](https://github.com/giordanidev/video-splitview/blob/5a9afedb9af203f330dc16ba9b0ee4de73e21205/README.md#L86-L98) | 2026-09-27 · GitHub 未识别许可 | 仅参考单侧听音和联动操作。原生双播放器按共同时间回看，不能承诺逐帧同步 |

也检索了 [Gitee 上的 DPlayer 候选](https://gitee.com/taoshengling/DPlayer/blob/master/package.json)。镜像维护和许可未充分核实。当前的本地链接、原生播放及按时间定位已经满足需求，没有引入整套播放器。

## 实现边界

- `studio_ui.py` 提供内联样式、静态图标、页面框架和播放器辅助。标题按纯文本处理，其余 HTML 插槽由对应渲染器转义。看板与总入口不包含脚本。各页不加载 CDN，不发送表单。跨盘指定输出可能包含本机文件地址。
- `dual_review.py` 按本次打开页面保存核对进度。账本仅用于展示，不在浏览器中对文件做摘要校验。正式验收按原有账本与门禁执行。`--json`、`--no-write` 均不写页面，批量写入前预查所有目标。单文件原子替换无法保证整批在断电等情况下同时完成。
- `media_report.py` 将页面版本与报告绑定。`commerce_media.py` 将页面版本与收据绑定，剪辑版本计算保持原有规则。`review_legacy.py` 用于重建旧页面。新增模板时须保留相应版本所依赖的样式、脚本和文字，避免以后复验旧包失败。不得把替换证据页当作升级手段。
- 盲评由保存的映射和页面摘要约束，复开时沿用已有对照。勾选、回看、切换和复制均不写投票、正式审片或授权记录。浏览器禁用脚本时使用原生控件、文件链接和文字时间码。

## 回归方法

在仓库根目录运行以下命令。标准库测试会用临时目录检查输出路径、状态、文件保护与旧版证据。浏览器测试为可选开发检查，使用已配好的 [Playwright Python](https://github.com/microsoft/playwright-python) 和本地 Chromium，指定 `--channel chrome` 可测已安装的 Chrome。请提供至少 4.5 秒、浏览器支持的本地 MP4。

```bash
python -m unittest discover -s tests -p "test_studio_ui.py" -v
python -m unittest discover -s tests -p "test_studio_flow.py" -k Board
python -m unittest discover -s tests -p "test_media_qc.py"
python -m unittest discover -s tests -p "test_commerce_media.py" -k EditTests
python -m unittest discover -s tests -p "test_blind_review.py"
python tests/browser_studio_ui.py --video "本地样片.mp4"
```

浏览器回归在临时目录复制样片，离线检查六类页面及五种宽度，同时测试关键点击、拒绝播放和拒绝复制。双片使用相同素材来测同步，抽样点与剪辑单为模拟数据，均不用于正式验收。

本轮另测 14 个页面、14 组视口，含 320px 手机宽度、横屏、长标题、缺轨与空片单。用 [axe-core](https://github.com/dequelabs/axe-core) 4.14.1 对桌面和窄屏做了 28 次扫描。修复时段按钮可见名称和朗读名称不一致的问题后，自动扫描没有报告违规。部分对比度和视频字幕仍需人工判断。桌面浏览器模拟不能替代真机、读屏器或不同编码环境的验收。
