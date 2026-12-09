# viggle-first-pass-automation 本地增强补丁

针对 `viggle-first-pass-automation` v1.0.0 本机安装版的本地增强。**不是上游发布物**，技能实体在 `~/.agents/skills/viggle-first-pass-automation/`，不随本仓库分发。

来源背景：2026-12-09《恋爱的条件》四人人物替换项目实测，详见 [四人替换的钉帧与头帧泄露](../cases/love-conditions-pins.md)。

## 补丁清单

| 文件 | 类型 | 作用 |
| --- | --- | --- |
| `workflow_adapter.patch` | 修改 | `compile_graph()` 增加 `pins` 参数，透传到节点 20 |
| `swap_project.patch` | 修改 | `register_prompt` / `set_prompt` / `revise` 增加 `pins`；CLI 加 `--pins` |
| `fix_head_leak.py` | 新增 | 回填每段开头的参考图排版泄露帧，保留音轨 |

## 应用方法

补丁以本机 v1.0.0 安装版为基准，`a/` 是原文件、`b/` 是改后文件：

```bash
cd ~/.agents/skills/viggle-first-pass-automation/scripts
cp swap_project.py swap_project.py.bak
cp workflow_adapter.py workflow_adapter.py.bak
patch -p0 swap_project.py < <本目录>/swap_project.patch
patch -p0 workflow_adapter.py < <本目录>/workflow_adapter.patch
cp <本目录>/fix_head_leak.py .
```

若 `patch` 因上游版本不同而冲突，按补丁里的上下文手工合并即可——改动量很小（`workflow_adapter` 3 行、`swap_project` 约 20 行）。

## 为什么需要这些补丁

### 1. `pins` 支持

上游默认把参考图当**纯外观参考**（`pins` 留空）。实测在这种配置下：

- 人物在画面里占 70% 高度时（如单人贴脸镜），替换正常
- 人物只有 60–100 px 高时（四人全身远景），**完全不换人**

《恋爱的条件》30 段里 22 段以宽景开头，属于系统性问题。四张参考图全部钉到输出第 1 帧（`pins=1,1,1,1`）后远景全部换对。

上游文档写「默认 pins 留空」，与这个场景冲突；本补丁只是让这个参数可以被逐段传入，不改变默认行为（不传仍是空字符串）。

### 2. `fix_head_leak.py`

`pins` 的代价是参考图被当作 keyframe 注入去噪早期，若参考图是白底角色卡/四视图排版，输出开头会出现 **4–7 帧的排版画面**。

该脚本的处理方式：逐帧测开头白底占比（>40% 判泄露），取第一个干净帧回填前面的泄露帧。

- **总帧数、分辨率、帧率不变**，`stage1-assemble` 的帧数校验照常通过
- **音轨用 `-c:a copy` 原样保留**，并加了「音轨丢失即报错」的保护
- 原文件先备份为 `版本/<段号>/v00N.pre-fix.mp4`

执行顺序固定：全部段一采完成 → `fix_head_leak.py` → `stage1-assemble`。回填必须放在接缝之前。

## 实测数据

四视图泄露帧数（同片三段）：7 / 4 / 6，**不固定**；回填后白底占比 46–56% → **0%**。

pins 帧号选择的对照实验：

| 配置 | 开头泄露 | 远景换人 |
| --- | --- | --- |
| 留空 | 无 | ✗ |
| `1, 5, 10, 15` | 0–0.6 s | ✓ |
| `17, 21, 25, 29` | 0–3.0 s | ✓ |
| **`1, 1, 1, 1`** | **0–0.29 s（4–7 帧）** | **✓** |

规律：`keyframe_until=0.9` 让关键帧约束覆盖早期去噪全程，**钉帧越早，被参考图占据的画面区间越短**。所以不要为了「避开开头」而把钉帧往后推。

## 不适用的情况

- 单人/近景为主的源片：`pins` 留空即可，不需要这两个补丁（对照案例「爱的魔法」单人占画面 70%，留空无任何泄露）
- 上游若在未来版本原生支持 `pins` 且调整了默认值，以官方实现为准，勿盲目套用
