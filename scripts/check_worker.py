"""工作室内部只读检查进程。一次加载规则，逐项返回与单文件 CLI 相同的输出。"""
import contextlib
import io
import json
import sys
from pathlib import Path

if __package__:
    from . import check_script, lint_prompt, validate_storyboard
else:
    import check_script
    import lint_prompt
    import validate_storyboard


def check_one(tool, args):
    # 仅接受总控生成的三种只读命令，禁止通过标准输入选择模块或启用写日志。
    if tool == "check_script.py" and args[1:] == ["--json"]:
        run = check_script.main
    elif (tool == "validate_storyboard.py" and args[1:3] == ["--no-log", "--json"]
          and (len(args) == 3 or (len(args) == 5 and args[3] == "--script"))):
        run = validate_storyboard.main
    elif (tool == "lint_prompt.py" and args[:1] in (["--text"], ["--table"])
          and args[2:] == ["--line", "general", "--json"]):
        run = lint_prompt.main
    else:
        raise ValueError("不支持的检查参数")
    path = args[1] if tool == "lint_prompt.py" else args[0]
    if not Path(path).is_absolute():
        raise ValueError("检查目标须为绝对路径")

    # 每个进程内串行调用，避免线程间共享 stdout。异常只影响当前文件。
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = run(args)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
        except Exception as exc:
            code = 4
            print(f"{type(exc).__name__}：{exc}", file=err)
    return [code, out.getvalue(), err.getvalue()]


if __name__ == "__main__":
    if sys.argv[1:] != ["--stdin"]:
        sys.exit(2)
    requests = json.load(sys.stdin.buffer)
    for request in requests:
        print(json.dumps(check_one(*request), ensure_ascii=True), flush=True)
