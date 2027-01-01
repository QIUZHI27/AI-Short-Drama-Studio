"""固定回归。只用隔离文件测回执与媒体身份，实片编码另行验收。"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import (concat_clips, dual_review, generation_trace, history_index, project_archive,
                     project_files, review_ledger, state_io, studio, task_ledger, versions)


class Versions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / "04_分镜"
        for d in studio.project_directories("short"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        self.script = self.root / "03_脚本/脚本.md"
        self.edit(1)
        self.page = self.folder / "审核/双轨审核.html"
        self.log = review_ledger.ledger_path(self.root)
        self.ledger = task_ledger.ledger_path(self.root)

    def edit(self, n):
        self.script.write_text(f"## 分镜\n|镜号|时间|画面|\n|---|---|---|\n|01|0-3s|改稿{n}|\n|02|3-6s|固定|\n",
                               encoding="utf-8")

    def call(self, fn, **args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = fn(SimpleNamespace(root=self.root, project=self.root, unit="本片", note="测试",
                                      model="", prompt_sha="", est_credits=0, force=False, **args))
        self.assertEqual(code, 0, out.getvalue())

    def generate(self, version, shot):
        rel = (f"成片/当前送审版_v{version:03d}.mp4" if shot == "整片"
               else f"视频段/段{shot}_v{version:03d}.mp4")
        spec = f"02_项目/输入{shot}.json"
        state_io.write_json(self.root / spec, dict(model="test", model_version="1", width=960,
                                                   height=544, seed=version, frames=48, fps=24,
                                                   prompt=f"独立测试{shot}第{version}稿"))
        self.call(task_ledger.cmd_submit, input_spec=spec, shot=shot)
        path = self.folder / rel
        path.write_bytes(f"{shot} v{version}".encode())
        self.call(task_ledger.cmd_result, shot=shot, attempt=version, status="success",
                  artifact=path.relative_to(self.root).as_posix(), actual_credits=0)
        return rel

    def mark(self, v, shot, verdict):
        self.call(review_ledger.cmd_mark, shot=f"本片/{shot}", file="", reviewer="测试",
                  attempt=v, verdict=verdict)

    def prepare(self, v):
        self.edit(v)
        keys = ["01", "02"] if v == 1 else ["01"]
        clips = [k + "=" + self.generate(v, k) for k in keys]
        return dict(version=v, clips=clips, film=self.generate(v, "整片"))

    def submit(self, v, verdict="pass"):
        args = self.prepare(v)
        self.assertFalse(versions.change(self.folder, **args)["applied"])
        self.assertFalse(versions._record(self.folder, v).exists())
        report = versions.change(self.folder, apply=True, **args)
        self.assertEqual(report["warning"], "")
        self.assertFalse(review_ledger.gate(self.root)["ok"])
        self.assertTrue(versions.inspect(self.folder)["ready"])
        if v == 1:
            self.mark(v, "02", "pass")
        self.mark(v, "01", verdict)
        self.mark(v, "整片", verdict)

    def archive(self, **opts):
        args = dict(project=False, file=None, list=False, verify=None, restore=None,
                    reason="隔离测试", apply=True)
        args.update(opts)
        return project_archive.run(self.root, studio.LAYOUT_SHORT, SimpleNamespace(**args), lambda: None)

    def audit(self):
        report = project_files.inspect(self.root, "short", studio.LAYOUT_SHORT, refs=True)
        self.assertTrue(report["ok"], report["conflicts"])
        self.assertTrue(review_ledger.gate(self.root)["ok"])

    def test_three_rounds_delivery_reject_retain_isolate_restore(self):
        self.submit(1)
        self.audit()
        versions.change(self.folder, apply=True)
        old = state_io.short_master(self.root)
        self.assertTrue(old.is_file())
        self.assertEqual(list((self.folder / "成片").glob("*.mp4")), [])
        self.audit()
        kept = self.folder / "视频段/段02_v001.mp4"
        self.edit(2)
        view = versions.inspect(self.folder)
        self.assertEqual(view["segments"], [kept])
        self.assertFalse(view["whole"])
        self.assertFalse(review_ledger.gate(self.root)["ok"])
        self.submit(2, "fail")
        self.assertFalse(old.exists())
        self.assertNotIn("v002.mp4", self.page.read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            versions.change(self.folder, apply=True)
        self.submit(3)
        self.audit()
        src = self.folder / "成片/当前送审版_v003.mp4"
        self.assertEqual(dual_review.collect(self.folder)["whole"], [src])
        self.assertEqual(len(list((self.folder / "视频段").glob("*.mp4"))), 2)
        self.assertTrue(kept.is_file())
        history = self.folder / "历史版本"
        self.assertEqual(len(list(history.rglob("*.mp4"))), 4)
        self.assertIn("驳回", (self.page.parent / versions.HISTORY).read_text(encoding="utf-8"))
        versions.change(self.folder, apply=True)
        self.audit()
        self.assertTrue(generation_trace.verify(self.root)["ok"])
        proof = [self.log, self.ledger, versions._record(self.folder, 1)]
        before = [p.read_bytes() for p in proof]
        path = "04_分镜/历史版本/片段/段01/v001.mp4"
        batch = self.archive(isolate=[path])["id"]
        self.assertFalse((self.root / path).exists())
        self.assertIn("废弃", history_index.resolve(self.root, path))
        self.audit()
        self.archive(verify=batch, apply=False)
        self.archive(restore=batch)
        self.assertTrue((self.root / path).is_file())
        self.audit()
        batch = self.archive(project=True)["id"]
        self.audit()
        self.archive(restore=batch)
        self.audit()
        self.assertEqual([p.read_bytes() for p in proof], before)

    def test_plain_text_ranges_invalidate_only_modified_segment(self):
        args = self.prepare(1)
        self.script.write_text("## 分镜\n0-3s：第一稿\n3-6s：固定", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "改稿"):
            versions.change(self.folder, apply=True, **args)
        before = versions._sources(self.root, self.folder, {})[0]
        self.script.write_text("## 分镜\n0-3s：第二稿\n3-6s：固定", encoding="utf-8")
        after = versions._sources(self.root, self.folder, {})[0]
        self.assertEqual(set(before), {"01", "02"})
        self.assertNotEqual(before["01"], after["01"])
        self.assertEqual(before["02"], after["02"])

    def test_edit_between_result_and_first_submission_cannot_reuse_reviews(self):
        args = self.prepare(1)
        for shot in ("01", "02", "整片"):
            self.mark(1, shot, "pass")
        self.edit(2)
        with self.assertRaisesRegex(ValueError, "改稿"):
            versions.change(self.folder, apply=True, **args)
        self.assertFalse((self.folder / versions.NAME).exists())

    def test_missing_swapped_tampered_and_conflicting_version(self):
        self.submit(1)
        for rel in ["视频段/段01_v001.mp4", "成片/当前送审版_v001.mp4", versions.NAME]:
            with self.subTest(path=rel):
                p = self.folder / rel
                old = p.read_bytes()
                p.unlink()
                for content in (None, b"{}" if rel == versions.NAME else b"wrong"):
                    if content:
                        p.write_bytes(content)
                    view = dual_review.collect(self.folder)
                    self.assertFalse(view["ready"])
                    self.assertFalse(view["whole"])
                    self.assertNotIn(p, view["segments"])
                    self.assertFalse(review_ledger.gate(self.root)["ok"])
                p.write_bytes(old)
        self.audit()
        data = versions.read(self.folder)
        data["shots"]["01"]["version"] = 3
        state_io.write_json(self.folder / versions.NAME, data)
        self.assertFalse(dual_review.collect(self.folder)["ready"])
        self.assertFalse(review_ledger.gate(self.root)["ok"])

    def test_existing_provenance_manifest_is_snapshotted_and_reset_by_shot(self):
        self.submit(1)
        manifest = self.folder / "视频段/_manifest.json"
        state_io.write_json(manifest, {"shots": [
            dict(shot=k, file=f"段{k}_v001.mp4", version=1, status="定稿") for k in ("01", "02")]})
        previous = manifest.read_bytes()
        args = self.prepare(2)
        with patch.object(history_index, "record_moves", side_effect=OSError("index")):
            with self.assertRaises(OSError):
                versions.change(self.folder, apply=True, **args)
        self.assertEqual(manifest.read_bytes(), previous)
        versions.change(self.folder, apply=True, **args)
        doc = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual([s["status"] for s in doc["shots"]], ["待核", "定稿"])
        self.assertEqual(doc["shots"][0]["file"], "段01_v002.mp4")
        self.assertEqual(len(list(self.root.rglob("_manifest.json.bak-*"))), 1)
        result = project_files.inspect(self.root, "short", studio.LAYOUT_SHORT, refs=True)
        self.assertTrue(result["ok"], result["conflicts"])

    def test_preflight_and_failure_recovery(self):
        self.submit(1)
        args = self.prepare(2)
        old = (self.folder / versions.NAME).read_bytes()
        with self.assertRaises(ValueError):
            versions.change(self.folder, version=2, clips=[], film=args["film"], apply=True)
        with self.assertRaises(ValueError):
            versions.change(self.folder, version=2, clips=args["clips"] * 2, film=args["film"], apply=True)
        with patch.object(history_index, "record_moves", side_effect=OSError("index")):
            with self.assertRaises(OSError):
                versions.change(self.folder, apply=True, **args)
        self.assertEqual((self.folder / versions.NAME).read_bytes(), old)
        self.assertTrue((self.folder / "视频段/段01_v001.mp4").is_file())
        self.assertFalse(versions._record(self.folder, 2).exists())
        versions.change(self.folder, apply=True, **args)

    def test_concat_only_current_and_no_partial_selection(self):
        self.submit(1)
        d = self.folder / "视频段"
        current = concat_clips.selected_files(d, "*.mp4")
        self.assertEqual(len(current), 2)
        (d / "段01_v099.mp4").write_bytes(b"extra")
        self.assertEqual(concat_clips.selected_files(d, "*.mp4"), current)
        with self.assertRaises(ValueError):
            concat_clips.selected_files(d, "*.mp4", ["段01_v099.mp4", "段02_v001.mp4"])
        with self.assertRaises(ValueError):
            concat_clips.selected_files(d, "*.mp4", ["段01_v001.mp4"])
        self.mark(1, "01", "fail")
        with self.assertRaises(ValueError):
            concat_clips.selected_files(d, "*.mp4")

    def test_legacy_conflict_and_same_name_substitution(self):
        film = self.folder / "成片/候选.mp4"
        other = self.folder / "成片/更晚.mp4"
        clip = self.folder / "视频段/段01_v001.mp4"
        for path in (film, clip, other):
            path.write_bytes(path.name.encode())
        self.assertFalse(dual_review.collect(self.folder)["whole"])
        other.unlink()
        for shot, path in (("整片", film), ("段01_v001", clip)):
            self.call(review_ledger.cmd_mark, shot=f"04_分镜/{shot}", verdict="pass",
                      reviewer="测试", file=path.relative_to(self.root).as_posix())
        self.assertTrue(review_ledger.gate(self.root)["ok"])
        second = clip.with_name("段02_v001.mp4")
        second.write_bytes(b"other")
        self.call(review_ledger.cmd_mark, shot="04_分镜/段02_v001", verdict="pass",
                  reviewer="测试", file=second.relative_to(self.root).as_posix())
        original = clip.read_bytes()
        clip.unlink()
        self.assertFalse(review_ledger.gate(self.root)["ok"])
        self.assertFalse(dual_review.collect(self.folder)["ready"])
        clip.write_bytes(original)
        self.call(review_ledger.cmd_mark, shot="04_分镜/段01_v001", verdict="pass",
                  reviewer="测试", file=second.relative_to(self.root).as_posix())
        self.assertFalse(review_ledger.gate(self.root)["ok"])
        self.assertFalse(dual_review.collect(self.folder)["ready"])
        self.call(review_ledger.cmd_mark, shot="04_分镜/段01_v001", verdict="pass",
                  reviewer="测试", file=clip.relative_to(self.root).as_posix())
        self.assertTrue(review_ledger.gate(self.root)["ok"])
        film.write_bytes(b"substituted")
        self.assertFalse(dual_review.collect(self.folder)["ready"])
        self.assertFalse(review_ledger.gate(self.root)["ok"])
