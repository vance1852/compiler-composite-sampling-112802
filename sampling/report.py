"""把诊断、求解结果与解释整理成可发布的报告。

报告区分三件事，不能混在一起：

1. ``rule_conflicts`` —— 同一规则内部或同一组内的语义冲突，换一批候选也仍然存在；
2. ``shortages`` —— 仅在这批候选/现场状态下资源不足；
3. ``parse_errors`` / ``name_errors`` —— 写错、名称作用域或片段绑定问题。

以及三份清单：可以正常成单的独立组、发布失败时要交待的失败与在办批次、
可复核的原计划条件与实际替代。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import syntax as ast
from .compile import CompiledPlan, CoverRule, DisjointRule, DuplicateRule, LimitRule, RelationRule
from .diagnostics import Diagnostic
from .model import PlanInput
from .resolve import Resolution
from .solve import (Alternative, Solution, UnsatCore, Task,
                    alternatives as build_alternatives,
                    minimal_cores, solve)

# 计划本身就矛盾（换一批候选也不会消失）
PLAN_CONFLICT_CODES = {"rule-inconsistent", "unit-mismatch",
                       "preference-without-rule", "duplicate-group",
                       "duplicate-fragment", "unknown-field"}
# 这些编码代表“这批候选不够”，交给求解器给出最小原因，不判成计划无效
CANDIDATE_SHORTAGE_CODES = {"empty-group", "rule-unsatisfiable"}


def _rule_origins(rule, data: PlanInput) -> list[str]:
    out = []
    refs = list(getattr(rule, "refs", ()) or ())
    refs += list(getattr(rule, "left_refs", ()) or ())
    refs += list(getattr(rule, "right_refs", ()) or ())
    for ref in dict.fromkeys(refs):
        candidate = data.candidates.get(ref)
        if candidate is None:
            continue
        state = data.derived(candidate)
        labels = []
        if state.received:
            labels.append("已收到：" + ", ".join(sorted(state.received)))
        if state.in_flight:
            labels.append("正在送达：" + ", ".join(sorted(state.in_flight)))
        if state.uncertain:
            labels.append("不确定：" + ", ".join(sorted(state.uncertain)))
        suffix = f"（{'；'.join(labels)}）" if labels else ""
        out.append(f"{ref}[{candidate.supplier}/{candidate.route_day}/{candidate.category}]"
                   f" 余 {state.remaining_scoops} 份{suffix}")
    return out


def _describe_rule(rule) -> dict:
    if isinstance(rule, CoverRule):
        return {"kind": "cover", "group": rule.group, "count": rule.count,
                "basis": rule.basis, "line": rule.line, "key": rule.key,
                "fragment": rule.fragment, "sites": list(rule.sites),
                "bindings": dict(rule.bindings)}
    if isinstance(rule, DisjointRule):
        return {"kind": "disjoint", "group": rule.group, "by": rule.dimension,
                "line": rule.line, "key": rule.key, "fragment": rule.fragment,
                "sites": list(rule.sites), "bindings": dict(rule.bindings)}
    if isinstance(rule, DuplicateRule):
        return {"kind": "duplicates", "group": rule.group, "count": rule.count,
                "basis": rule.basis, "line": rule.line, "key": rule.key,
                "fragment": rule.fragment, "sites": list(rule.sites),
                "bindings": dict(rule.bindings)}
    if isinstance(rule, RelationRule):
        return {"kind": rule.kind, "left": rule.left, "right": rule.right,
                "line": rule.line, "key": rule.key, "fragment": rule.fragment,
                "sites": list(rule.sites)}
    if isinstance(rule, LimitRule):
        return {"kind": "limit", "resource": rule.resource, "amount": rule.amount,
                "unit": rule.unit, "group": rule.group, "line": rule.line,
                "key": rule.key}
    return {"kind": type(rule).__name__, "key": getattr(rule, "key", "")}


def _describe_origin(rule) -> list[dict]:
    out = []
    for origin in getattr(rule, "origins", ()) or ():
        out.append({"group": origin.group, "source": origin.source,
                    "line": origin.line})
    return out


@dataclass
class PlanReport:
    status: str = "ok"                     # ok | infeasible | blocked | invalid
    errors: list[Diagnostic] = field(default_factory=list)
    warnings: list[Diagnostic] = field(default_factory=list)
    rule_conflicts: list[dict] = field(default_factory=list)
    shortages: list[dict] = field(default_factory=list)
    independent_groups: list[dict] = field(default_factory=list)
    unsolved_groups: list[dict] = field(default_factory=list)
    solution: Solution | None = None
    alternatives: list[Alternative] = field(default_factory=list)
    release: dict = field(default_factory=dict)
    revision: dict = field(default_factory=dict)
    raw_tasks: list[dict] = field(default_factory=list)

    def to_dict(self, data: PlanInput | None = None) -> dict:
        return {
            "status": self.status,
            "errors": [d.to_dict() for d in self.errors],
            "warnings": [d.to_dict() for d in self.warnings],
            "rule_conflicts": self.rule_conflicts,
            "shortages": self.shortages,
            "independent_groups": self.independent_groups,
            "unsolved_groups": self.unsolved_groups,
            "tasks": [t.to_dict(data) for t in self.raw_tasks] if data is not None
                     else self.raw_tasks,
            "alternatives": [a.to_dict() for a in self.alternatives],
            "release": self.release,
            "revision": self.revision,
        }

    def render(self, data: PlanInput | None = None) -> str:
        lines: list[str] = []
        label = {"ok": "计划可执行", "infeasible": "本批不可办",
                 "blocked": "等待不确定候选", "invalid": "计划本身无效"}[self.status]
        lines.append(f"状态：{label}")
        if self.rule_conflicts:
            lines.append("")
            lines.append("同一规则/同组内的冲突（换候选也不会消失）：")
            for item in self.rule_conflicts:
                lines.append(f"  - 第 {item['line']} 行 {item['rule']['kind']}：{item['message']}")
                for source in item.get("origins", []):
                    lines.append(f"      来源：{source}")
        if self.shortages:
            lines.append("")
            title = ("这批候选/现场状态下的资源不足"
                     if self.status == "infeasible" else
                     "导致暂时无解的原因（核实不确定候选后应可办）")
            lines.append(title + "：")
            for item in self.shortages:
                lines.append(f"  - {item['summary']}")
                for rule in item["rules"]:
                    lines.append(f"      牵涉第 {rule['line']} 行 {rule['kind']}"
                                 + (f"（片段 {rule['fragment']} → {', '.join(rule['sites'])}）"
                                    if rule.get("fragment") else ""))
                for note in item.get("notes", []):
                    lines.append(f"      · {note}")
                if item.get("candidates"):
                    lines.append("      · 涉及候选：" + "；".join(item["candidates"]))
        if self.unsolved_groups:
            lines.append("")
            lines.append("需要一起看的失败组：")
            for item in self.unsolved_groups:
                lines.append(f"  - 失败组 {item['core']}：{', '.join(item['groups'])}")
        if self.independent_groups:
            lines.append("")
            lines.append("仍可正常成单的独立组：")
            for group in self.independent_groups:
                lines.append(f"  - {group['group']}：{group['task_count']} 项任务，"
                             f"候选 {', '.join(group['candidates'])}")
        if self.solution is not None:
            lines.append("")
            lines.append("任务单：")
            for task in sorted(self.solution.tasks, key=lambda t: (t.candidate, t.lab)):
                slot = f"，槽 {task.slot}" if task.slot is not None else ""
                lines.append(f"  - {task.candidate} → {task.lab}{slot} [{task.state}]")
            if self.solution.preference_values:
                lines.append("  可选项达成：" + "；".join(
                    f"{key}={value:g}" for key, value in self.solution.preference_values.items()))
        if self.alternatives:
            lines.append("")
            lines.append("替代安排（换掉某一份时）：")
            for alt in self.alternatives:
                flag = "可维持" if alt.keeps_independence and alt.keeps_duplicates else "会改变"
                lines.append(f"  - 换掉 {alt.removed}：{flag} —— {alt.note}")
        if self.release:
            lines.append("")
            for line in self.release.get("lines", []):
                lines.append(f"  {line}")
        if self.revision:
            lines.append("")
            lines.append("复核记录：")
            for line in self.revision.get("lines", []):
                lines.append(f"  {line}")
        if self.errors:
            lines.append("")
            lines.append("错误：")
            for item in self.errors:
                lines.append("  " + item.render())
        if self.warnings:
            lines.append("")
            lines.append("提示：")
            for item in self.warnings:
                lines.append("  " + item.render())
        return "\n".join(lines)


def _classify(diagnostics: list[Diagnostic]) -> tuple[list[Diagnostic], list[Diagnostic]]:
    errors = [d for d in diagnostics if d.is_error]
    warnings = [d for d in diagnostics if not d.is_error]
    return errors, warnings


def compile_and_report(program: ast.Program, resolution: Resolution,
                       plan: CompiledPlan, data: PlanInput,
                       previous_tasks: tuple[Task, ...] = ()) -> PlanReport:
    report = PlanReport()
    errors, warnings = _classify(plan.diagnostics)
    report.errors = errors
    report.warnings = warnings

    hard_errors = [d for d in errors if d.code not in CANDIDATE_SHORTAGE_CODES]
    if hard_errors:
        report.status = "invalid"

    # -- 计划内部冲突 ----------------------------------------------------
    for diagnostic in errors:
        if diagnostic.code in PLAN_CONFLICT_CODES:
            report.rule_conflicts.append({
                "line": diagnostic.line,
                "message": diagnostic.message,
                "rule": {"kind": diagnostic.code, "key": ",".join(sorted(diagnostic.minimal))},
                "origins": [str(o) for o in diagnostic.origins],
                "minimal": sorted(diagnostic.minimal, key=str),
            })

    if report.status == "invalid":
        report.release = _release_block(data, reason="计划源码未通过语义检查，未发布任何任务")
        return report

    # -- 求解 ------------------------------------------------------------
    outcome = solve(plan, data, previous=previous_tasks)
    if not outcome.satisfiable:
        cores, remaining = minimal_cores(plan, data)
        report.status = _blocked_or_infeasible(plan, data)
        for core in cores:
            report.shortages.append(_core_entry(core, data))
        if not cores:
            report.shortages.append({
                "summary": "强制规则叠加后无解，但无法归约为单一原因；请检查片段绑定与站点目录",
                "rules": [], "notes": [],
            })
        report.independent_groups = _independent_groups(plan, data, remaining)
        report.unsolved_groups = _unsolved_groups(plan, cores, data)
        if report.status == "blocked":
            reason = ("暂时无法发布任务单：有候选尚未确定是否已经取出；"
                      "核清之前不为它们开新单")
        else:
            reason = "本批不可办；以下已接受/在途批次不受影响"
        report.release = _release_block(data, reason=reason)
        report.revision = _revision_block(plan, data, None)
        return report

    report.solution = outcome.solution
    report.raw_tasks = list(outcome.solution.tasks)
    report.independent_groups = _all_groups(plan, data, outcome.solution)
    report.alternatives = build_alternatives(plan, data, outcome.solution)
    report.release = _release_block(data, reason="")
    report.revision = _revision_block(plan, data, outcome.solution)
    return report


def _has_uncertain(data: PlanInput) -> bool:
    return any(d.state == "uncertain" for d in data.dispatch)


def _blocked_or_infeasible(plan: CompiledPlan, data: PlanInput) -> str:
    """区分“只差不确定候选是否已经取出”和“这批候选本身就不够”。

    若把不确定候选视为可用后任务可办，则状态是 ``blocked``：先核实取没取，
    核实后可能就能生成任务单，不应发布会失败的单子。
    """
    if not _has_uncertain(data):
        return "infeasible"
    from .solve import solve as _solve
    if _solve(plan, data, allow_uncertain=True).satisfiable:
        return "blocked"
    return "infeasible"


def _core_entry(core: UnsatCore, data: PlanInput) -> dict:
    rules = []
    origins: list[str] = []
    for rule in core.rules:
        rules.append(_describe_rule(rule))
        for origin in _describe_origin(rule):
            if origin["source"] == "program":
                text = f"{origin['group']}（计划第 {origin['line']} 行的 group 定义）"
            elif origin["source"] == "input":
                text = f"{origin['group']}（输入数据）"
            else:
                text = f"{origin['group']}（站点 {origin['source']} 的局部目录，第 {origin['line']} 行引用）"
            if text not in origins:
                origins.append(text)
    summary_parts = []
    for rule in core.rules:
        if isinstance(rule, CoverRule):
            summary_parts.append(f"需 {rule.group} 覆盖 {rule.count} 个 {rule.basis}")
        elif isinstance(rule, DisjointRule):
            summary_parts.append(f"{rule.group} 按 {rule.dimension} 去重")
        elif isinstance(rule, DuplicateRule):
            summary_parts.append(f"{rule.group} 在同一候选上要 {rule.count} 份不同实验室留样")
        elif isinstance(rule, LimitRule):
            summary_parts.append(f"{rule.resource} 上限 {rule.amount} {rule.unit}")
        elif isinstance(rule, RelationRule):
            summary_parts.append(f"{rule.left} 与 {rule.right} 不得共用实物")
    candidates: list[str] = []
    for rule in core.rules:
        for item in _rule_origins(rule, data):
            if item not in candidates:
                candidates.append(item)
    return {
        "summary": " + ".join(summary_parts) if summary_parts else "无解",
        "rules": rules,
        "origins": origins,
        "notes": core.shortage,
        "candidates": candidates,
        "minimal": sorted({rule.key for rule in core.rules}),
    }


def _unsolved_groups(plan: CompiledPlan, cores: list[UnsatCore],
                     data: PlanInput) -> list[dict]:
    """列出每个失败核心牵涉的组，说明这些组要一起看才能看出为何不可办。"""
    out = []
    for index, core in enumerate(cores, start=1):
        groups: list[str] = []
        for rule in core.rules:
            for name in (getattr(rule, "group", None),
                         getattr(rule, "left", None),
                         getattr(rule, "right", None)):
                if name and name not in groups:
                    groups.append(name)
        out.append({"core": index, "groups": groups,
                    "rules": [rule.key for rule in core.rules]})
    return out
def _independent_groups(plan: CompiledPlan, data: PlanInput, remaining: list) -> list[dict]:
    """互不牵涉失败核心、可单独成单的组。"""
    if not remaining:
        return []
    subset = CompiledPlan.from_requirements(remaining)
    outcome = solve(subset, data)
    if not outcome.satisfiable:
        return []
    groups: dict[str, set[str]] = {}
    for rule in remaining:
        refs = getattr(rule, "refs", None)
        group = getattr(rule, "group", None)
        if refs is None or group is None:
            continue
        groups.setdefault(group, set()).update(refs)
    return [{"group": group, "candidates": sorted(refs),
             "task_count": len([t for t in outcome.solution.tasks
                                if t.candidate in refs])}
            for group, refs in sorted(groups.items()) if refs]


def _all_groups(plan: CompiledPlan, data: PlanInput, solution: Solution) -> list[dict]:
    out = []
    seen = set()
    for rule in plan.requirements:
        group = getattr(rule, "group", None)
        refs = getattr(rule, "refs", None)
        if group is None or refs is None or group in seen:
            continue
        seen.add(group)
        tasks = [t for t in solution.tasks if t.candidate in set(refs)]
        out.append({"group": group, "candidates": sorted(set(refs)),
                    "task_count": len(tasks)})
    return out


def _release_block(data: PlanInput, reason: str) -> dict:
    lines = []
    if reason:
        lines.append(f"发布失败：{reason}")
    in_progress = [d for d in data.dispatch if d.is_in_progress]
    if in_progress:
        lines.append("正在办理的批次（已接受或已收到，不可被当作自由资源）：")
        for item in sorted(in_progress, key=lambda d: (d.lot, d.lab)):
            lines.append(f"    {item.lot} → {item.lab} [{item.state}]")
    else:
        lines.append("没有正在办理的批次。")
    completed = [d for d in data.dispatch if d.state == "received"]
    if completed:
        lines.append("已经完成的取样凭据（本轮不改动）：")
        for item in sorted(completed, key=lambda d: (d.lot, d.lab)):
            lines.append(f"    {item.lot} → {item.lab}")
    uncertain = [d for d in data.dispatch if d.state == "uncertain"]
    if uncertain:
        lines.append("状态不确定、本轮不用于新任务的批次：")
        for item in sorted(uncertain, key=lambda d: (d.lot, d.lab)):
            lines.append(f"    {item.lot} → {item.lab}")
    return {"reason": reason, "lines": lines,
            "in_progress": [{"lot": d.lot, "lab": d.lab, "state": d.state}
                            for d in in_progress],
            "completed": [{"lot": d.lot, "lab": d.lab}
                          for d in data.dispatch if d.state == "received"],
            "uncertain": [{"lot": d.lot, "lab": d.lab} for d in uncertain]}


def _revision_block(plan: CompiledPlan, data: PlanInput,
                    solution: Solution | None) -> dict:
    lines: list[str] = []
    entries = []
    for revision in data.revisions:
        entries.append({"id": revision.id, "text": revision.text,
                        "scope": revision.scope})
        lines.append(f"原计划条件 {revision.id}：{revision.text}（{revision.scope}）")
    # 已完成的取样凭据与本轮是否有解无关：始终原样保留，不重算
    for dispatch in sorted((d for d in data.dispatch if d.state == "received"),
                           key=lambda d: (d.lot, d.lab)):
        lines.append(f"已完成的 {dispatch.lot} → {dispatch.lab} 保留不变（凭据不重算）")
    if solution is not None:
        for rule in plan.requirements:
            if isinstance(rule, RelationRule) and rule.kind == "reuse":
                lines.append(f"允许共用实物的关系：{rule.left} 与 {rule.right} 可复用同一份")
    return {"entries": entries, "lines": lines,
            "completed": [{"lot": d.lot, "lab": d.lab}
                          for d in data.dispatch if d.state == "received"]}


def explain_group(plan: CompiledPlan, data: PlanInput, group: str) -> dict:
    rules = [rule for rule in plan.requirements if getattr(rule, "group", None) == group]
    return {"group": group, "rules": [_describe_rule(rule) for rule in rules],
            "candidates": _rule_origins(rules[0], data) if rules else []}
