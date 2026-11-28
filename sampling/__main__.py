"""命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .api import compile_source, publish
from .model import PlanInput
from .solve import Task


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------

def _load_source(target: str) -> tuple[str, str | None]:
    path = Path(target)
    if path.is_dir():
        from fixture_tool import load
        source, _ = load(path)
        return source, str(path / "inputs.json")
    return path.read_text(encoding="utf-8"), None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sampling", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    comp = sub.add_parser("compile", help="编译并求解一份计划")
    comp.add_argument("source", help="program.txt 或含 manifest 的交接目录")
    comp.add_argument("--inputs", help="inputs.json；目录形式时默认同目录")
    comp.add_argument("--out", help="把报告与任务单发布到该新目录")
    comp.add_argument("--json", help="把完整报告写到该文件；- 表示标准输出")
    comp.add_argument("--explain", help="只解释某组的规则与候选")
    comp.add_argument("--feedback", help="json 文件：上一轮实际接下的任务与反馈")
    comp.add_argument("--next-round", action="store_true",
                      help="把反馈并入输入并生成下一轮输入与已接受任务")

    args = parser.parse_args(argv)
    if args.command == "compile":
        source, default_inputs = _load_source(args.source)
        inputs_path = args.inputs or default_inputs
        if not inputs_path:
            print("需要 --inputs 指定业务输入", file=sys.stderr)
            return 2
        records = json.loads(Path(inputs_path).read_text(encoding="utf-8"))
        data = PlanInput.from_dict(records)
        previous = _load_previous(args.feedback)
        result = compile_source(source, data, previous)
        if args.explain:
            from .report import explain_group
            print(json.dumps(explain_group(result.plan, data, args.explain),
                             ensure_ascii=False, indent=2))
            return 0
        text = result.report.render(data)
        payload = result.report.to_dict(data)
        if args.json:
            # --json 时标准输出只放 JSON，人能读的摘要改到标准错误
            print(text, file=sys.stderr)
        else:
            print(text)
        if args.out:
            feedback = None
            if args.feedback:
                feedback = json.loads(Path(args.feedback).read_text(encoding="utf-8"))
                if isinstance(feedback, dict):
                    feedback = feedback.get("accepted", [])
            info = publish(result, args.out, feedback=feedback,
                           next_round=args.next_round)
            stream = sys.stderr if args.json == "-" else sys.stdout
            print(f"\n已发布到 {info['directory']}", file=stream)
        if args.json:
            blob = json.dumps(payload, ensure_ascii=False, indent=2)
            if args.json == "-":
                print(blob, file=sys.stdout)
            else:
                Path(args.json).write_text(blob + "\n", encoding="utf-8")
        return 0 if result.report.status in ("ok", "blocked") else 1
    return 2


def _load_previous(path: str | None) -> tuple[Task, ...]:
    if not path:
        return ()
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        raw = raw.get("accepted", [])
    tasks = []
    for item in raw:
        tasks.append(Task(candidate=str(item["lot"]), lab=str(item["lab"]),
                          slot=item.get("slot"),
                          state=str(item.get("state", "accepted"))))
    return tuple(tasks)


if __name__ == "__main__":
    raise SystemExit(main())
