"""公开 CI 使用合成文稿与本地临时远端，不读取维护者的安装目录。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "check_skill.py"
GATE = ROOT / ".github" / "release_k5.py"
MARKER = "synthetic-local-only-9f73"


def document(lines=30, version="1.0.0"):
    rows = ["---", "name: sample", "description: demo", "metadata:",
            f"  version: {version}", "---", "# Example", "edit here"]
    return "\n".join(rows + [f"row {n}" for n in range(len(rows), lines)]) + "\n"


class ReleaseK5Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "public"
        self.repo.mkdir()
        self.local = self.root / "installed sample"
        self.local.mkdir()
        self.public = self.repo / "SKILL.md"
        self.private = self.local / "SKILL.md"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_ALLOW_PROTOCOL="file", PYTHONUTF8="1")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.commit(document())
        self.git("tag", "v1.0.0")
        self.private.write_bytes(document().replace("edit here", MARKER + "\nedit here")
                                 .replace("\n", "\r\n").encode())

    def invoke(self, *args, ok=True, cwd=None):
        proc = subprocess.run(args, cwd=cwd or self.repo, env=self.env, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=40)
        data = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        self.assertNotIn(MARKER, data)
        self.assertEqual(proc.returncode == 0, ok, data)
        return data

    def git(self, *args, **kwargs):
        return self.invoke("git", *args, **kwargs)

    def commit(self, text):
        self.public.write_bytes(text.encode())
        self.git("add", "SKILL.md")
        self.git("commit", "-qm", "fixture")

    def check(self, *args, installed=None, **kwargs):
        return self.invoke(sys.executable, "-I", "-B", "-X", "utf8", GATE,
                           "--installed", installed or self.local, *args, **kwargs)

    def test_strict_mode_and_default_json(self):
        for count in (499, 500, 501):
            with self.subTest(count=count):
                self.public.write_bytes(document(count).rstrip("\n").replace("\n", "\r\n").encode())
                for strict in (True, False):
                    args = ["--strict-k5"] if strict else []
                    ok = count < 500 or not strict
                    data = json.loads(self.invoke(sys.executable, "-B", CHECKER, self.repo,
                                                  "--json", *args, ok=ok))
                    self.assertEqual(data["ok"], ok)
                    findings = [(i["rule"], i["level"]) for i in data["findings"]]
                    self.assertEqual(findings, [] if count < 500 else
                                     [("K5", "FAIL" if strict else "WARN")])

    def test_unrelated_warnings_stay_nonblocking(self):
        refs = self.repo / "references"
        refs.mkdir()
        (refs / "long.md").write_text("line\n" * 110, encoding="utf-8")
        self.public.write_bytes((document() + "references/long.md\n").encode())
        data = json.loads(self.invoke(sys.executable, "-B", CHECKER, self.repo,
                                      "--strict-k5", "--json"))
        self.assertTrue(data["ok"])
        self.assertEqual([(f["rule"], f["level"]) for f in data["findings"]], [("K7", "WARN")])

    def test_preserve_existing_hooks_and_refuse_custom_config(self):
        hooks = self.repo / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        original = hooks / "pre-push"
        original.write_bytes(b"# unrelated\n")
        self.check("--install-hook", ok=False)
        self.assertEqual(original.read_bytes(), b"# unrelated\n")
        self.git("config", "core.hooksPath", "custom-hooks")
        self.assertIn("hooksPath", self.check("--install-hook", ok=False))
        self.assertFalse((self.repo / "custom-hooks").exists())

    def test_plain_install_and_version_change(self):
        self.private.write_bytes(document().encode())
        self.public.write_bytes(document(499, "1.1.0").encode())
        self.assertIn("合并版 499 行", self.check())
        self.public.write_bytes(b"")
        self.check(ok=False)

    def test_merge_boundaries_and_no_writes(self):
        original = self.private.read_bytes()
        for count in (498, 499, 500):
            self.public.write_bytes(document(count, "1.1.0").encode())
            report = self.check(ok=count == 498)
            self.assertIn(f"开发版 {count} 行", report)
            self.assertIn(f"合并版 {count + 1} 行", report)
        self.assertEqual(original, self.private.read_bytes())
        self.assertEqual(self.public.read_bytes(), document(500, "1.1.0").encode())
        self.assertEqual(self.git("status", "--porcelain").strip(), "M SKILL.md")

    def test_each_copy_blocks_independently(self):
        self.private.write_bytes(document().replace("edit here\n", "").encode())
        self.public.write_bytes(document(500, "1.1.0").encode())
        self.assertIn("合并版 499 行", self.check(ok=False))
        self.private.write_bytes(document().replace("edit here", (MARKER + "\n") * 8 + "edit here").encode())
        self.public.write_bytes(document(492, "1.1.0").encode())
        self.assertIn("合并版 500 行", self.check(ok=False))

    def test_unverifiable_inputs_are_blocked_and_redacted(self):
        self.check("--ref", "no-such-revision", ok=False)
        self.check(installed=self.repo, ok=False)
        child = self.repo / "sub"
        child.mkdir()
        self.check("--ref", "HEAD", installed=self.repo, cwd=child, ok=False)
        self.public.write_bytes(self.private.read_bytes())
        self.assertIn("误复制", self.check(ok=False))
        self.public.write_bytes(document().replace("edit here", "conflict").encode())
        self.private.write_bytes(document().replace("edit here", MARKER).encode())
        self.assertIn("冲突", self.check(ok=False))
        for bad in (b"", b"\xff", document(version="9.9.9").encode(),
                    document().replace("sample", "other").encode()):
            self.private.write_bytes(bad)
            self.check(ok=False)
        self.private.unlink()
        self.check(ok=False)

    def test_tag_hook_reads_target_not_worktree(self):
        remote = self.root / "test.git"
        self.git("init", "--bare", "-q", remote)
        self.check("--install-hook")
        hook = self.repo / ".git" / "hooks" / "pre-push"
        saved = hook.read_bytes()
        self.check("--install-hook", ok=False)
        self.assertEqual(hook.read_bytes(), saved)
        self.commit(document(499, "1.1.0"))
        self.git("tag", "-a", "v1.1.0", "-m", "over budget")
        self.git("tag", "candidate")
        self.commit(document(498, "1.1.0"))
        self.git("tag", "v1.1.1")
        self.assertIn("K5", self.git("push", remote, "refs/tags/v1.1.1",
                                     "refs/tags/v1.1.0", ok=False))
        self.assertEqual(self.git("ls-remote", "--tags", remote), "")
        self.assertIn("K5", self.git("push", remote, "candidate:refs/tags/v1.2.0", ok=False))
        self.public.write_bytes(document(501).encode())
        self.git("push", remote, "refs/tags/v1.1.1")
        self.assertIn("refs/tags/v1.1.1", self.git("ls-remote", "--tags", remote))
        self.private.unlink()
        self.git("push", remote, "HEAD:refs/heads/main")
        self.git("push", remote, ":refs/tags/v1.1.1")
        self.assertEqual(self.git("ls-remote", "--tags", remote), "")
