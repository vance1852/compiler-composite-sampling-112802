"""供库调用与命令行共用的端到端入口。

典型的库调用::

    from sampling import compile_source, publish
    result = compile_source(source_text, PlanInput.from_dict(records))
    publish(result, "compiled/", feedback=feedback, next_round=True)
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from . import syntax as ast
from .compile import CompiledPlan, compile_plan
from .diagnostics import unique
from .model import PlanInput, Update
from .parser import parse
from .report import PlanReport, compile_and_report
from .resolve import Resolution, resolve
from .solve import Task


@dataclass
class CompiledResult:
    program: ast.Program
    resolution: Resolution
    plan: CompiledPlan
    report: PlanReport
    data: PlanInput

    @property
    def ok(self) -> bool:
        return self.report.status == "ok"


def compile_source(source: str, data: PlanInput,
                   previous_tasks: tuple[Task, ...] = ()) -> CompiledResult:
    data = data.reconciled()
    program, parse_diagnostics = parse(source)
    diagnostics = list(parse_diagnostics)
    if program.lines and not parse_diagnostics:
        resolution = resolve(program, data)
        diagnostics.extend(resolution.diagnostics)
        plan = compile_plan(program, resolution, data)
    else:
        resolution = Resolution()
        plan = CompiledPlan(diagnostics=list(diagnostics))
    if parse_diagnostics:
        plan.diagnostics = list(plan.diagnostics) + list(parse_diagnostics)
    plan.diagnostics = unique(plan.diagnostics)
    report = compile_and_report(program, resolution, plan, data, previous_tasks)
    return CompiledResult(program=program, resolution=resolution, plan=plan,
                          report=report, data=data)


def compile_directory(source_root: str | Path,
                      previous_tasks: tuple[Task, ...] = ()) -> CompiledResult:
    from fixture_tool import load
    source, records = load(source_root)
    return compile_source(source, PlanInput.from_dict(records), previous_tasks)


def publish(result: CompiledResult, directory: str | Path,
            feedback: list[dict] | None = None,
            next_round: bool = False) -> dict:
    """把本次编译与任务单写进新目录；可选地用反馈生成下一轮的输入。"""
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    report = result.report.to_dict(result.data)
    (out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "report.txt").write_text(result.report.render(result.data) + "\n",
                                    encoding="utf-8")
    if feedback is not None:
        (out / "feedback.json").write_text(
            json.dumps(feedback, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if next_round:
        data = _apply_feedback(result.data, feedback or [])
        (out / "next_inputs.json").write_text(
            json.dumps(_inputs_to_dict(data), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        accepted = _accepted_tasks(result)
        (out / "accepted_tasks.json").write_text(
            json.dumps(accepted, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"directory": str(out), "status": result.report.status}


def _accepted_tasks(result: CompiledResult) -> list[dict]:
    if result.report.solution is None:
        return []
    return [task.to_dict(result.data) for task in result.report.solution.new_tasks()]


def _apply_feedback(data: PlanInput, feedback: list[dict]) -> PlanInput:
    """在已经并入旧反馈的数据上，再追加本轮真正接下的任务与新反馈。

    ``data`` 已是 ``reconciled()`` 后的状态；这里只追加新条目，不重放旧反馈，
    因此下一轮的输入不会把同一动作算两遍。
    """
    next_data = data.copy()
    for item in feedback:
        event = item.get("event")
        if event is None:
            continue
        update = Update.from_dict({k: v for k, v in item.items() if v is not None})
        next_data.apply_update(update)
    return next_data


def _inputs_to_dict(data: PlanInput) -> dict:
    return {
        "lots": [
            {"lot": c.ref, "supplier": c.supplier, "route_day": c.route_day,
             "risk": c.risk, "scoops": c.scoops, "category": c.category,
             "coastal": c.coastal, "available_slots": list(c.slots),
             **({"shipped": True} if c.shipped else {})}
            for c in sorted(data.candidates.values(), key=lambda c: c.ref)
        ],
        "labs": [
            {"lab": lab.ref, "accepts": list(lab.accepts),
             "windows": list(lab.windows)}
            for lab in sorted(data.labs.values(), key=lambda l: l.ref)
        ],
        "dispatch": [
            {"lot": d.lot, "lab": d.lab, "state": d.state}
            for d in data.dispatch
        ],
        "updates": [
            {k: v for k, v in {"lot": u.lot, "event": u.event, "lab": u.lab,
                               "scoops": u.scoops,
                               "replaces_lab": u.replaces_lab}.items() if v is not None}
            for u in data.updates
        ],
        "constraint_revisions": [
            {"id": r.id, "text": r.text, "scope": r.scope} for r in data.revisions
        ],
        "depot_catalogs": {
            depot: {group: list(refs) for group, refs in catalog.groups.items()}
            for depot, catalog in data.catalogs.items()
        },
    }
