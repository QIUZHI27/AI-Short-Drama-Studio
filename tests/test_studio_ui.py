"""生成页契约与双轨审核的真实 CLI 回归，不需要浏览器或视频编码器。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from scripts import blind_review, studio_board
from scripts import dual_review as dual


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def select(self, name, **attrs):
        return [kv for tag, kv in self.tags if tag == name and attrs.items() <= kv.items()]


class DualReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.shots = self.base / "花 & 雾 #2" / "07_分镜"
        self.ep = self.shots / "第2集"
        self.dest = self.ep / "审核" / dual.OUT_NAME
        self.video = self.put("成片/整片 #2 50% & '花'.mp4")
        self.first = self.put("视频段/段02_v003.mp4")
        self.last = self.put("视频段/段10_v001.mov")

    def put(self, name, body=b"fixture"):
        path = self.ep / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return path

    def command(self, *args, code=0):
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", dual.__file__, *args],
                              check=False, capture_output=True, encoding="utf-8", timeout=10)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        return proc.stdout

    def linked(self, page, address):
        url = urlsplit(address)
        self.assertFalse(url.scheme or url.netloc or url.query or url.fragment)
        return (page.parent / unquote(url.path)).resolve(strict=True)

    def test_nested_and_custom_outputs_keep_one_player_with_portable_links(self):
        for dest in (self.dest, self.base / "共享 #1" / "页面.htm"):
            flags = [] if dest == self.dest else ["--out", dest]
            self.command(self.ep, *flags, "--title", "</title><script>123</script>")
            text = dest.read_text(encoding="utf-8")
            self.assertNotIn(str(self.base), text)
            self.assertNotIn("<script>123", text)
            page = Page(text)
            player, = page.select("video")
            self.assertEqual(self.linked(dest, player["src"]), self.video)
            self.assertIn("%23", player["src"])
            self.assertIn("%25", player["src"])
            clips = page.select("a", **{"class": "clip"})
            self.assertEqual([self.linked(dest, a["href"]) for a in clips], [self.video, self.first, self.last])
            self.assertEqual(len(page.select("input", type="checkbox")), 11)
            self.assertEqual(len(page.select("script")), 1)
            self.assertFalse(page.select("form"))
            self.assertNotIn("localStorage", text)
            self.command(self.ep, *flags, "--title", "二次生成")
            self.assertIn("二次生成", dest.read_text(encoding="utf-8"))

    def test_sorted_batch_custom_index_backlinks_and_read_only_modes(self):
        ten = self.shots / "第10集"
        ten.mkdir()
        index = self.base / "共享 #2" / "多集 & 进度.html"
        args = [self.shots, "--all", "--out", index]
        data = json.loads(self.command(*args, "--json", code=1))
        self.assertEqual([e["episode"] for e in data["episodes"]], ["第2集", "第10集"])
        self.assertEqual([e["ready"] for e in data["episodes"]], [True, False])
        self.command(*args, "--no-write", code=1)
        self.assertFalse(index.parent.exists() or self.dest.parent.exists())
        self.command(*args, code=1)
        home = Page(index.read_text(encoding="utf-8"))
        self.assertFalse(home.select("script"))
        self.assertEqual(len(home.select("input", id="gaps")), 1)
        links = [tag for tag in home.select("a") if not tag["href"].startswith("#")]
        self.assertEqual([self.linked(index, a["href"]) for a in links], [self.dest, ten / "审核" / dual.OUT_NAME])
        for link in links:
            out = self.linked(index, link["href"])
            content = out.read_text(encoding="utf-8")
            self.assertIn(dual.MARKER, content)
            back = [a for a in Page(content).select("a") if a["href"].endswith(".html")]
            self.assertEqual([self.linked(out, a["href"]) for a in back], [index])
            if out != self.dest:
                self.assertIn("等待加入视频", content)
                self.assertNotIn("<video ", content)

    def test_protect_media_foreign_pages_links_and_late_conflicts(self):
        foreign = self.put("审核/其他.html", studio_board.MARKER.encode())
        alias = self.ep / "别名.html"
        os.link(foreign, alias)
        for protected in (self.first, foreign, alias):
            before = protected.read_bytes()
            self.command(self.ep, "--out", protected, code=2)
            self.assertEqual(protected.read_bytes(), before)
        self.command(self.shots, "--all", "--out", self.dest, code=2)
        conflict = self.shots / "第3集" / "审核" / dual.OUT_NAME
        conflict.parent.mkdir(parents=True)
        conflict.write_bytes(b"not generated")
        self.command(self.shots, "--all", code=2)
        self.assertFalse(self.dest.exists())
        self.assertEqual(conflict.read_bytes(), b"not generated")
        self.assertFalse((self.shots / "审核").exists())

    def test_v450_pages_can_be_refreshed_by_their_own_generator_only(self):
        self.put("审核/" + dual.OUT_NAME, "<title>双轨审核 · 标题</title>整片轨看段间，逐段轨看单镜".encode())
        self.command(self.ep)
        self.assertIn(dual.MARKER, self.dest.read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            dual._check_output(self.dest, index=True)
        self.assertFalse(studio_board.is_board(self.dest.read_bytes()[:16384]))

    def test_ledger_episode_version_path_and_review_have_to_agree(self):
        old = self.put("视频段/段02_v001.mp4")
        ref = {"path": "07_分镜/第2集/视频段/" + self.first.name, "version": 3,
               "sha256": dual.ledger_check.sha256_file(self.first)}
        selected = {**ref, "visual_review": "approve"}
        shot = {"shot_number": "02", "gate": {"decision": "approved"}, "versions": [selected], "adopted": ref}
        other = {"shot_number": 2, "gate": {"decision": "revise"}, "current": {"version": 1}}
        ledger = {"kind": "episode_ledger", "episodes": [
            {"episode": 1, "shots": [other]}, {"episode": "第02集", "shots": [shot]},
        ]}

        def collect():
            (self.shots / dual.LEDGER_NAME).write_text(json.dumps(ledger), encoding="utf-8")
            return dual.collect(self.ep)["ledger_map"]

        states = collect()
        self.assertEqual(dual._clip(self.first, states)[:2], ("段 02", "approved"))
        self.assertEqual(dual._clip(old, states)[1], "其他版本")
        self.assertEqual(dual._clip(self.last, states)[:2], ("段 10", "未登记"))
        ref["path"] = "第1集/视频段/" + self.first.name
        self.assertNotEqual(dual._clip(self.first, collect())[1], "approved")
        ref["path"] = selected["path"]
        for entries in ([], [1], [dict(ref)], [{**selected, "archived": True}],
                        [{**selected, "visual_review": "reject"}]):
            shot["versions"] = entries
            with self.subTest(versions=entries):
                self.assertEqual(dual._clip(self.first, collect())[1], "待核对")
        shot["versions"] = [selected]
        shot["adopted"] = {"version": 3}
        self.put("视频段/02_v003.webm")
        self.command(self.ep, code=1)
        self.assertNotIn('data-state="approved"', self.dest.read_text(encoding="utf-8"))
        ledger["episodes"][1]["shots"].append(shot)
        self.assertFalse(collect())

    def test_bad_or_ambiguous_ledger_is_an_explicit_warning(self):
        shared = {"kind": "episode_ledger", "episodes": [{"shots": [
            {"shot_number": 2, "gate": {"decision": "approved"}, "adopted": {"version": 3}},
        ]}]}
        (self.shots / dual.LEDGER_NAME).write_text(json.dumps(shared), encoding="utf-8")
        info = dual.collect(self.ep)
        self.assertFalse(info["ledger_map"])
        self.assertIn("唯一对应", "".join(info["gaps"]))
        self.put(dual.LEDGER_NAME, b'{"episodes": [],"episodes": []}')
        report = json.loads(self.command(self.ep, "--json", code=1))
        self.assertFalse(report["ready"])
        self.assertIn("账本无法读取", "".join(report["gaps"]))
        self.assertFalse(self.dest.exists())


class Comparison(unittest.TestCase):
    def test_anonymous_choices_no_background_submission_or_external_resources(self):
        key = "a" * 32
        names = blind_review._names(key, [{"artifact": "甲.mp4"}, {"artifact": "乙.mov"}])
        text = blind_review._page(key, names).decode()
        page = Page(text)
        self.assertEqual([v["src"] for v in page.select("video")], names)
        self.assertEqual([b["data-choice"] for b in page.select("button") if "data-choice" in b],
                         list(blind_review.CHOICES))
        self.assertIn("disabled", page.select("button", id="copy")[0])
        self.assertIn("readonly", page.select("input", id="vote")[0])
        self.assertEqual(len(page.select("input", type="range")), 1)
        self.assertNotIn("__PAIR__", text)
        self.assertIn("--pair " + key, text)
        for forbidden in ("甲.mp4", "乙.mov", "fetch(", "localStorage", "<form", "http://", "https://"):
            self.assertNotIn(forbidden, text)
