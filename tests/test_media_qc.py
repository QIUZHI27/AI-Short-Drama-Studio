"""技术信号和语义证据仅用于定位。用模拟后端测接口，GPU 回归另行验证。"""
import copy
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from scripts import (
    generation_trace,
    history_index,
    media_qc,
    media_report,
    media_semantics,
    media_signals,
    prompt_compiler,
    review_ledger,
    task_ledger,
)


class QualityWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "作品"
        self.scripts = Path(media_qc.__file__).parent
        shutil.copytree(self.scripts.parent / "examples" / "prompt-compiler", self.root)
        self.file = self.root / "成片 & 副本.mp4"
        self.file.write_bytes(b"temporary")
        self.signals = {"ok": True, "available": True, "findings": [], "backend": {},
                        "video": {"frames": 96, "width": 1280, "height": 720, "duration": 4, "fps": 24},
                        "audio": {"present": True}}
        self.backend = patch.object(media_signals, "inspect_media", side_effect=self.measure)
        self.mock_media = self.backend.start()
        self.addCleanup(self.backend.stop)
        self.key = ("--unit", "第1集", "--shot", "01")

    def measure(self, path, *, samples, **_):
        if samples is not None:
            samples.append({"frame": 1, "time": 0})
        return self.signals

    def cli(self, name, cmd, *args, expected=0):
        p = subprocess.run([sys.executable, "-S", "-X", "utf8", self.scripts / (name + ".py"),
                            cmd, self.root, *args], check=False, capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(p.returncode, expected, p.stdout + p.stderr)
        return json.loads(p.stdout) if "--json" in args else p.stdout

    def compile(self):
        args = ("--intent", "intent.zh.json", "--target", "seedance.json", *self.key)
        result = self.cli("prompt_compiler", "compile", *args, "--output", "_inputs/shot.json", "--json")
        self.assertTrue(result["written"])
        self.assertNotIn("林舟", json.dumps(result, ensure_ascii=False))
        return result["input_sha256"]

    def save(self, report):
        tag = media_qc._digest(report)
        name = media_report.save(self.root, report, tag)
        return tag, self.root / name

    def test_compile_submit_artifact_and_current_report(self):
        digest = self.compile()
        args = ("--input-spec", "_inputs/shot.json", "--expect-input-sha", digest)
        self.cli("task_ledger", "submit", "--unit", "第2集", "--shot", "01", *args, expected=3)
        self.assertFalse(task_ledger.ledger_path(self.root).exists())
        self.cli("task_ledger", "submit", *self.key, *args)
        with self.assertRaises(ValueError):
            media_qc.inspect(self.root, unit="第1集", shot="01")
        self.cli("task_ledger", "result", *self.key, "--status", "success", "--attempt", "1",
                 "--actual-credits", "1", "--artifact", self.file.name)
        report = media_qc.inspect(self.root, unit="第1集", shot="01")
        self.assertEqual(report["source"]["input_sha256"], digest)
        self.assertEqual(report["source"]["attempt"], 1)
        tag, _ = self.save(report)
        check = self.cli("studio", "check", "--incremental", "--media-report", tag, "--json", expected=1)
        row, = [r for r in check["results"] if r["name"].startswith("media_qc")]
        self.assertTrue(row["ok"], row)
        self.assertFalse(review_ledger.ledger_path(self.root).exists())
        self.cli("task_ledger", "submit", *self.key, *args)
        self.assertTrue(media_qc.verify(self.root, tag)["ok"])
        with self.assertRaises(ValueError):
            media_qc.verify(self.root, tag, require_current=True)
        self.file.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            media_qc.verify(self.root, tag)
        with self.assertRaises(ValueError):
            media_qc.inspect(self.root, unit="第1集", shot="01", attempt=1)
        self.assertEqual(self.mock_media.call_count, 1)

    def test_drift_and_historical_replay_without_present_sources(self):
        digest = self.compile()
        self.cli("task_ledger", "submit", *self.key, "--input-spec", "_inputs/shot.json")
        intent = self.root / "intent.zh.json"
        original = json.loads(intent.read_bytes())
        intent.write_text(json.dumps(original), encoding="utf-8")
        self.assertEqual(generation_trace.capture(self.root, "_inputs/shot.json")["sha256"], digest)
        original["camera"] = "改为侧面固定机位。"
        intent.write_text(json.dumps(original), encoding="utf-8")
        failure = self.cli("generation_trace", "verify", "--json", expected=1)
        self.assertIn("intent_sha256", str(failure))
        self.assertNotIn("侧面固定机位", str(failure))
        intent.unlink()
        historical = self.cli("generation_trace", "show", *self.key, "--json")
        self.assertEqual(historical["input_sha256"], digest)
        self.assertNotIn("prompt", historical["trace"])

    def test_derived_metadata_is_checked_but_not_a_generation_variable(self):
        self.compile()
        trace = generation_trace.capture(self.root, "_inputs/shot.json")
        data = copy.deepcopy(trace)
        data["compiled"]["segments"][0]["start"] = True
        data["sha256"] = media_qc._digest({k: v for k, v in data.items() if k != "sha256"})
        with self.assertRaises(ValueError):
            generation_trace.validate(data)
        path = self.root / "_inputs/shot.json"
        spec = json.loads(path.read_bytes())
        spec["prompt"] = "改" + spec["prompt"][1:]
        path.write_text(json.dumps(spec), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "编译结果"):
            generation_trace.capture(self.root, "_inputs/shot.json")
        intent = self.root / "intent.zh.json"
        update = json.loads(intent.read_bytes())
        update["camera"] = "向前推到特写。"
        intent.write_text(json.dumps(update), encoding="utf-8")
        revised = prompt_compiler.compile_spec(self.root, intent.name, "seedance.json", unit="第1集", shot="01")
        path.write_text(json.dumps(revised), encoding="utf-8")
        new = generation_trace.capture(self.root, "_inputs/shot.json")
        self.assertEqual(generation_trace.diff_fields(trace, new), ["prompt"])
        book = self.root / "_continuity.json"
        changed = json.loads(book.read_bytes())
        changed["shots"][0]["scene"] = "另一场"
        book.write_text(json.dumps(changed), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "continuity_sha256"):
            generation_trace.capture(self.root, "_inputs/shot.json")

    def test_standalone_missing_audio_and_disabled_semantics(self):
        self.signals["audio"]["present"] = False
        data = media_qc.inspect(self.root, video=self.file.name)
        self.assertTrue(data["ok"])
        self.assertEqual(data["semantics"]["status"], "not_requested")
        self.assertFalse((self.root / "_eval").exists())
        data = media_qc.inspect(self.root, video=self.file.name, require_audio=True)
        self.assertFalse(data["ok"])
        tag, page = self.save(data)
        self.assertIn("%26", page.read_text(encoding="utf-8"))
        self.assertFalse(media_qc.verify(self.root, tag)["ok"])
        with self.assertRaises(ValueError):
            media_qc.verify(self.root, tag, require_current=True)

    def test_template_identity_and_legacy_page_are_verified_byte_for_byte(self):
        report = media_qc.inspect(self.root, video=self.file.name)
        self.assertEqual(report["page_version"], 2)
        original = {k: v for k, v in report.items() if k != "page_version"}
        # 固定报告号下由 v4.5.0 原模板生成，避免用同一个新渲染器自证兼容。
        frozen = media_report._bound_page(original, "a" * 64)
        self.assertEqual(hashlib.sha256(frozen.encode()).hexdigest(),
                         "158f8564f35dc96b614d3fda1dfca1118549ae5996fb10b1d3e5e52daae1c3ab")
        for current, other in [(original, report), (report, original)]:
            tag, page = self.save(current)
            self.assertTrue(media_qc.verify(self.root, tag)["ok"])
            exact = page.read_bytes()
            for changed in (exact.replace(b"\n", b"\r\n"), media_report._bound_page(other, tag).encode()):
                page.write_bytes(changed)
                with self.assertRaisesRegex(ValueError, "回看片页"):
                    media_qc.verify(self.root, tag)
            page.write_bytes(exact)
        for unknown in (True, 2.0, "2", 3):
            with self.subTest(version=unknown), self.assertRaisesRegex(ValueError, "版本"):
                self.save({**report, "page_version": unknown})

    def test_short_report_location_depth_and_frozen_legacy_template(self):
        for name in ("02_项目", "03_脚本", "04_分镜", "05_最终成片"):
            (self.root / name).mkdir()
        source = f"04_分镜/{self.file.name}"
        self.file.rename(self.root / source)
        report = media_qc.inspect(self.root, video=source)
        for data in (report, {k: v for k, v in report.items() if k != "page_version"}):
            tag, page = self.save(data)
            self.assertEqual(page, self.root / "02_项目/_eval/media" / tag / "index.html")
            self.assertFalse((self.root / "_eval").exists())
            self.assertEqual(media_report.load(self.root, tag), data)
            self.assertTrue(media_qc.verify(self.root, tag)["ok"])
            html = page.read_text(encoding="utf-8")
            self.assertIn(f'src="../../../../{quote(source)}"', html)
            if "page_version" in data:
                self.assertIn(f'href="../../../../{quote(source)}"', html)
            page.write_bytes(media_report._bound_page(data, tag).encode("utf-8"))
            with self.assertRaisesRegex(ValueError, "回看片页"):
                media_qc.verify(self.root, tag)

    def test_short_existing_root_eval_stays_in_place(self):
        report = media_qc.inspect(self.root, video=self.file.name)
        tag, page = self.save(report)
        before = page.read_bytes()
        for name in ("02_项目", "03_脚本", "04_分镜", "05_最终成片"):
            (self.root / name).mkdir()
        self.assertEqual(self.save(report), (tag, page))
        self.assertEqual(page.read_bytes(), before)
        self.assertTrue(media_qc.verify(self.root, tag)["ok"])
        self.assertFalse((self.root / "02_项目/_eval").exists())
        (self.root / "02_项目/_eval").mkdir()
        with self.assertRaises(ValueError):
            self.save(report)
        self.assertEqual(page.read_bytes(), before)
        self.assertFalse((self.root / "02_项目/_eval/media").exists())

    def test_media_history_moves_only_the_player_and_preserves_the_original_report(self):
        (self.root / "02_项目").mkdir()
        report = media_qc.inspect(self.root, video=self.file.name)
        tag, page = self.save(report)
        receipt = page.with_name("report.json")
        original = receipt.read_bytes()
        sha = report["source"]["sha256"]
        src = self.file
        for name in ("主片.mp4", "旧版本.mp4", "隔离.mp4", self.file.name):
            dest = self.root / name
            src.rename(dest)
            history_index.record_move(self.root, src, dest, sha)
            self.assertEqual(receipt.read_bytes(), original)
            self.assertIn(quote(name), page.read_text(encoding="utf-8"))
            self.assertTrue(media_qc.verify(self.root, tag)["ok"])
            with self.assertRaises(ValueError):
                media_qc.verify(self.root, tag, require_current=True)
            src = dest

    def test_index_write_failure_restores_original_player(self):
        (self.root / "02_项目").mkdir()
        report = media_qc.inspect(self.root, video=self.file.name)
        tag, page = self.save(report)
        original = page.read_bytes()
        other = self.root / "临时移交.mp4"
        self.file.rename(other)
        with patch.object(history_index.state_io, "write_json", side_effect=OSError("模拟索引失败")):
            with self.assertRaisesRegex(OSError, "模拟索引失败"):
                history_index.record_move(self.root, self.file, other, report["source"]["sha256"])
        self.assertEqual(page.read_bytes(), original)
        page.write_bytes(original + b"changed")
        with self.assertRaisesRegex(ValueError, "拒绝覆盖"):
            history_index.record_move(self.root, self.file, other, report["source"]["sha256"])
        self.assertEqual(page.read_bytes(), original + b"changed")
        self.assertEqual(history_index.entries(self.root), [])

    def test_audio_outside_video_does_not_offer_an_impossible_seek(self):
        self.signals["findings"] = [
            media_qc._finding("MS6", "音频", "复核", "WARN", start=a, end=b, frame=None)
            for a, b in [(-2, -1), (-0.1, 1.0), (4.05, 4.1)]
        ]
        _, page = self.save(media_qc.inspect(self.root, video=self.file.name))
        html = page.read_text(encoding="utf-8")
        self.assertEqual(html.count("此时间在画面范围外"), 2)
        self.assertEqual(html.count('<button data-time="'), 1)
        self.assertIn('data-time="0.000000"', html)
        self.assertIn("-0.100s", html)

    def test_html_encoding_and_report_integrity(self):
        plan = self.root / "plan.json"
        ref = self.root / "ref.png"
        ref.write_bytes(b"reference")
        plan.write_text(json.dumps({"version": 1, "references": [{"label": "手", "path": ref.name}]}),
                        encoding="utf-8")
        risk = {"frame": 1, "time": 0.0, "score": -0.31}
        evidence = {"kind": "text", "worst": risk, "label": "<script>unsafe</script>",
                    "effective_roi": [0, 0, 1, 1], "mean": -0.31, "frames": [risk]}
        sem = {"status": "checked", "ok": True, "evidence": [evidence]}
        with patch.object(media_semantics, "inspect_semantics", return_value=sem):
            data = media_qc.inspect(self.root, video=self.file.name, plan=plan.name, model_dir=self.root)
        self.assertTrue(data["ok"])
        self.assertEqual(data["findings"][0]["rule"], "MQ5")
        tag, page = self.save(data)
        self.assertEqual(self.save(data), (tag, page))
        self.assertNotIn("<script>unsafe", page.read_text(encoding="utf-8"))
        self.assertTrue(media_qc.verify(self.root, tag)["ok"])
        ref.write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "参考图"):
            media_qc.verify(self.root, tag)
        ref.write_bytes(b"reference")
        page.write_text("modified", encoding="utf-8")
        with self.assertRaises(ValueError):
            media_qc.verify(self.root, tag)
        with self.assertRaises(ValueError):
            self.save(data)
        self.assertEqual(page.read_text(encoding="utf-8"), "modified")
        page.with_name("report.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "指纹"):
            media_qc.verify(self.root, tag)

    def test_no_partial_result_on_changed_clip_or_unavailable_backend(self):
        self.mock_media.side_effect = None
        self.mock_media.return_value = {"available": False, "ok": False, "findings": [], "reason": "CUDA unavailable"}
        result = media_qc.inspect(self.root, video=self.file.name, model_dir=self.root)
        self.assertFalse(result["ok"])
        self.assertEqual(result["semantics"]["status"], "unavailable")
        self.assertEqual(result["semantics"]["evidence"], [])
        self.mock_media.side_effect = lambda *a, **kw: self.file.write_bytes(b"new") and self.signals
        with self.assertRaisesRegex(ValueError, "变更"):
            media_qc.inspect(self.root, video=self.file.name)

    def test_reject_bad_plan_and_missing_assets_before_compute(self):
        plan = self.root / "plan.json"
        for bad in ({"version": 1, "anchors": [{"positive": "中文", "negative": "abc", "label": "对照"}]},
                    {"version": True}, {"version": 1, "references": [{"path": "../r.png", "label": "t"}]}):
            plan.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(ValueError):
                media_qc.inspect(self.root, video=self.file.name, plan=plan.name)
        self.cli("media_qc", "verify", "--report-id", "../", "--json", expected=1)
        self.mock_media.assert_not_called()
