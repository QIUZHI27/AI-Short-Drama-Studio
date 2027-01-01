#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多集项目脚手架（ai-short-drama-studio 技能）。

短剧按 11 个顶层目录建档。所有阶段路径、剧本与尾帧模板均复用 studio.py。
保留本入口用于仅建立骨架，无需 studio.json 与控制文档的场景。

用法:
    python init_project.py <项目目录> [--episodes N]
    python init_project.py --selftest
退出码: 0=成功, 2=用法错误
"""
import argparse
import sys
import tempfile
from pathlib import Path

if __package__:
    from . import studio
else:
    import studio

TOP_DIRS = studio.DRAMA_TOP_DIRS


def init_project(root, episodes):
    root = Path(root).resolve()
    try:
        if episodes < 1:
            raise ValueError("集数须为正")
        existing = studio.project_form(root)
        if existing and existing != "drama":
            raise ValueError(f"已有 {existing} 项目，禁止混建短剧")
        if existing:
            if studio.pending_intake(root, existing):
                raise ValueError("正在投放素材，请先按 studio.py prepare 的核对结果正式建档")
            cfg = studio.load_config(root)
            if studio.detect_layout(root, cfg) != "v3" or studio.resolve_layout(root, cfg) != studio.LAYOUT_V3:
                print(f"识别到旧布局，保留原目录和文件：{root}")
                return 0
        studio.create_skeleton(root, "drama", episodes)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"短剧目录已就绪：{root}，共检查 {episodes} 集，保留已有文件。")
    return 0


def selftest():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "我的漫剧"
        rc = init_project(root, 3)
        assert rc == 0
        # 十一目录结构断言
        for name in TOP_DIRS:
            assert (root / name).is_dir(), name
        assert (root / "02_项目文档" / "history").is_dir()
        # 10_发布 必须存在（2026-12-06 修：此前 TOP_DIRS 漏了它，短剧项目缺发布目录）
        assert (root / "10_发布").is_dir(), "10_发布 目录未创建"
        for ep in range(1, 4):
            assert (root / "04_剧本" / f"第{ep}集" / "剧本.md").is_file()
            for name in ("03_故事", "06_表演", "08_提示词"):
                assert (root / name / f"第{ep}集").is_dir(), f"{name}/{ep}"
            shots = root / "07_分镜" / f"第{ep}集"
            assert shots.is_dir() and (shots / "视频段").is_dir()
            assert (shots / "成片").is_dir()
            # 审核/ 与 废弃/ 必须有落点（2026-12-06；双轨审核页与废弃隔离区）
            assert (shots / "审核").is_dir(), f"第{ep}集缺 审核/"
            assert (shots / "废弃").is_dir(), f"第{ep}集缺 废弃/"
            assert (shots / "尾帧.md").is_file()
        assert not (root / "07_分镜" / "第4集").exists(), "episodes=3 不应创建第4集"
        # 幂等：改内容后重跑，内容不被覆盖
        marker = "已有内容不覆盖"
        script = root / "04_剧本" / "第1集" / "剧本.md"
        script.write_text(marker, encoding="utf-8")
        init_project(root, 3)
        assert script.read_text(encoding="utf-8") == marker, "重跑覆盖了已有内容"
        # 扩容：episodes=5 时补建 4/5 集
        init_project(root, 5)
        assert (root / "04_剧本" / "第5集" / "剧本.md").is_file(), "扩容未补建"
    print("selftest PASS（十一目录结构 / 幂等不覆盖 / 扩容补建）")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project", nargs="?", help="项目目录（不存在则创建）")
    ap.add_argument("--episodes", type=int, default=1, help="集数，默认 1")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    if not args.project:
        ap.print_help()
        return 2
    if args.episodes < 1:
        print("--episodes 必须 ≥1")
        return 2
    return init_project(args.project, args.episodes)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
