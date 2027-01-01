"""本地发版预检。只输出行数和错误类别，合并结果不落入工作树。"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_skill import MAX_BODY_LINES, k5_budget, parse_frontmatter, strip_quotes  # noqa: E402


class Blocked(Exception):
    pass


def git(*args):
    return subprocess.run(
        ["git", *args], stdin=subprocess.DEVNULL, capture_output=True, check=True,
    ).stdout


def identity(text, label):
    fields, err = parse_frontmatter(text)
    if err or not strip_quotes(fields.get("name", "")) or not strip_quotes(fields.get("description", "")):
        raise Blocked(f"{label}缺少有效的技能信息")
    header = text.split("\n---", 1)[0]
    versions = re.findall(
        r"""(?m)^  version:[ \t]*["']?(\d+\.\d+\.\d+)["']?[ \t]*$""", header)
    if len(versions) != 1 or not re.search(r"(?m)^metadata:[ \t]*$", header):
        raise Blocked(f"{label}无法确定 metadata.version")
    if "\0" in text or re.search(r"(?m)^(?:<<<<<<<|=======|>>>>>>>)(?: |$)", text):
        raise Blocked(f"{label}存在异常内容或未解决的合并冲突")
    return strip_quotes(fields["name"]), versions[0]


def text_of(data):
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def read_commit(ref):
    try:
        commit = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip().decode()
        return text_of(git("cat-file", "blob", commit + ":SKILL.md"))
    except subprocess.CalledProcessError:
        raise Blocked("无法读取指定提交的 SKILL.md，请检查本地提交与版本标签") from None


def merge(installed, base, public):
    with tempfile.TemporaryDirectory(prefix="release-k5-") as folder:
        work = Path(folder).resolve()
        if work.is_relative_to(Path.cwd().resolve()) or work.is_relative_to(ROOT):
            raise Blocked("请将系统临时目录设在仓库外")
        paths = [work / key for key in ("local", "base", "candidate")]
        for path, text in zip(paths, (installed, base, public)):
            path.write_bytes(text.encode("utf-8"))
        try:
            return text_of(git("merge-file", "--stdout", "--diff3", *paths))
        except subprocess.CalledProcessError:
            raise Blocked("三方合并冲突或失败，请在本地核对后重新检查") from None


def check(public, installed):
    candidate = identity(public, "开发版")
    local = identity(installed, "安装版")
    if candidate[0] != local[0]:
        raise Blocked("开发版和安装版的技能名不一致")
    base = read_commit("refs/tags/v" + local[1])
    if identity(base, "公开基线") != local:
        raise Blocked("本地版本标签与安装版的技能名或版本不一致")
    if public == installed and installed != base:
        raise Blocked("公开候选与含本地修改的安装版完全相同，请排查误复制")
    merged = merge(installed, base, public)
    if identity(merged, "合并版") != candidate:
        raise Blocked("合并结果与待发布版本不一致")

    failed = False
    for label, data in (("开发版", public), ("合并版", merged)):
        count, remaining = k5_budget(data)
        state = f"需精简 {-remaining} 行" if remaining < 0 else f"剩余 {remaining} 行"
        print(f"[K5] {label} {count} 行，须少于 {MAX_BODY_LINES} 行，{state}", flush=True)
        failed |= remaining < 0
    if failed:
        raise Blocked("SKILL.md 篇幅超限")


def install_hook(installed):
    """安装到本克隆的默认 hooks 目录，不覆盖已有钩子或依赖之后检出的代码。"""
    import shlex
    import shutil

    config = subprocess.run(["git", "config", "--get", "core.hooksPath"], capture_output=True)
    if config.returncode != 1:
        raise Blocked("请在已有 hooksPath 中接入检查，未修改钩子配置")
    hooks = Path(git("rev-parse", "--git-path", "hooks").decode().strip()).resolve()
    target = hooks / "pre-push"
    if hooks.is_relative_to(installed):
        raise Blocked("安装版不能与钩子目录重叠")
    if target.exists() or target.is_symlink():
        raise Blocked("已存在 pre-push，请保留原钩子并手动接入")
    hooks.mkdir(exist_ok=True)
    # 固定已审核的程序副本，避免切换分支后自动执行其他分支的脚本。
    runtime = Path(tempfile.mkdtemp(prefix="release-k5-", dir=hooks))
    (runtime / "scripts").mkdir()
    (runtime / "bin").mkdir()
    script = runtime / "bin" / "release_k5.py"
    shutil.copyfile(__file__, script)
    shutil.copyfile(ROOT / "scripts" / "check_skill.py", runtime / "scripts" / "check_skill.py")
    command = shlex.quote(Path(sys.executable).as_posix())
    command += " -I -B -X utf8 " + shlex.quote(script.as_posix())
    command += " --installed " + shlex.quote(installed.as_posix())
    source = f"""#!/bin/sh
# release-k5: {runtime.name}
while read -r local_ref local_oid remote_ref remote_oid; do
    case "$remote_ref" in
        refs/tags/v[0-9]*)
            case "$local_oid" in
                *[!0]*) {command} --ref "$local_oid" </dev/null || exit 1 ;;
            esac ;;
    esac
done
exit 0
"""
    with target.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(source)
    target.chmod(0o755)
    print("[K5] 已为本仓库安装版本标签推送前检查")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", required=True, type=Path, help="本地已安装的技能根目录")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--install-hook", action="store_true", help="为当前克隆安装版本标签推送前检查")
    mode.add_argument("--ref", help="检查指定提交或标签，默认检查当前工作树")
    args = parser.parse_args()
    try:
        local = (args.installed / "SKILL.md").resolve(strict=True)
        root = Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve()
        os.chdir(root)
        source = root / "SKILL.md"
        public = read_commit(args.ref) if args.ref is not None else text_of(source.read_bytes())
        if local.is_relative_to(root) or (source.exists() and source.samefile(local)):
            raise Blocked("安装版须在仓库外，不能以开发版代替")
        check(public, text_of(local.read_bytes()))
        if args.install_hook:
            install_hook(local.parent)
    except Blocked as exc:
        print(f"[K5] 阻止发版。{exc}", file=sys.stderr)
        return 1
    except (OSError, UnicodeError, subprocess.CalledProcessError):
        print("[K5] 无法读取版本或完成检查，请核对 Git、安装目录与 UTF-8 编码", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
