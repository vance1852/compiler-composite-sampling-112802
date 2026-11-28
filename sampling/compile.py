"""把已解析、已绑定作用域的计划编译成可求解的约束模型。

这里只做 *与候选数据无关* 的语义检查：

* 同一条规则自身是否自相矛盾（例如覆盖与去重压在同一个维度上）；
* 两组之间的重用关系是否互相打架；
* 组级负担的单位是否与取样确认的“份样”混用。

候选数量不够、实验室不够、份样不够，都属于 *这批候选下* 的资源不足，
由 :mod:`sampling.report` 在求解失败时给出最小原因，不在这里判成规则冲突。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import syntax as ast
from .diagnostics import Diagnostic, Origin
from .model import PlanInput
from .resolve import Resolution, Scope


@dataclass(frozen=True)
class CoverRule:
    group: str
    count: int
    basis: str                 # candidate | distinct:supplier | ...
    refs: tuple[str, ...]
    line: int
    sites: tuple[str, ...]
    bindings: tuple[tuple[str, str], ...]
    fragment: str | None
    fragment_line: int | None
    origins: tuple[Origin, ...]

    @property
    def dimension(self) -> str | None:
        if self.basis.startswith("distinct:"):
            return self.basis.split(":", 1)[1]
        return None

    @property
    def basis_label(self) -> str:
        dimension = self.dimension
        return f" {dimension}" if dimension else "候选"

    @property
    def key(self) -> str:
        return f"cover:{self.group}:{self.count}:{self.basis}"


@dataclass(frozen=True)
class DisjointRule:
    group: str
    dimension: str
    refs: tuple[str, ...]
    line: int
    sites: tuple[str, ...]
    bindings: tuple[tuple[str, str], ...]
    fragment: str | None
    fragment_line: int | None
    origins: tuple[Origin, ...]

    @property
    def key(self) -> str:
        return f"disjoint:{self.group}:{self.dimension}"


@dataclass(frozen=True)
class DuplicateRule:
    group: str
    count: int
    basis: str
    refs: tuple[str, ...]
    line: int
    sites: tuple[str, ...]
    bindings: tuple[tuple[str, str], ...]
    fragment: str | None
    fragment_line: int | None
    origins: tuple[Origin, ...]

    @property
    def dimension(self) -> str | None:
        if self.basis.startswith("distinct:"):
            return self.basis.split(":", 1)[1]
        return None

    @property
    def key(self) -> str:
        return f"duplicates:{self.group}:{self.count}:{self.basis}"


@dataclass(frozen=True)
class RelationRule:
    """两组之间的样本重用关系：separate 不得共用实物，reuse 允许。"""

    kind: str                 # separate | reuse
    left: str
    right: str
    left_refs: tuple[str, ...]
    right_refs: tuple[str, ...]
    line: int
    sites: tuple[str, ...] = ()
    bindings: tuple[tuple[str, str], ...] = ()
    fragment: str | None = None
    fragment_line: int | None = None
    origins: tuple[Origin, ...] = ()

    @property
    def group(self) -> str:
        return f"{self.left}|{self.right}"

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.left}:{self.right}"


@dataclass(frozen=True)
class LimitRule:
    resource: str
    amount: int
    unit: str
    group: str | None
    refs: tuple[str, ...]
    line: int
    dimension: str = "total"

    @property
    def key(self) -> str:
        return f"limit:{self.resource}:{self.dimension}:{self.amount}:{self.unit}:{self.group}"

    @property
    def unit_problem(self) -> str | None:
        if self.unit in ("scoop", "sample"):
            return None
        if self.unit in ("lab", "laboratory"):
            if self.group is None:
                return None      # 全局负担按“使用了几家实验室”计量是合法的
            return (f"组级约束 {self.group!r} 把负担单位写成 {self.unit!r}，"
                    "而取样确认与其它组级约束以“份样（scoop）”计量；"
                    "实验室数不能直接当作份样数，两者不能混算")
        return (f"资源 {self.resource!r} 的负担单位是 {self.unit!r}，"
                "而取样确认与组级约束以“份样（scoop）”计量；"
                "不同单位不能直接相加，也不能拿别的计量当份样数")


@dataclass(frozen=True)
class PreferRule:
    priority: int
    group: str | None
    target: str
    params: tuple[tuple[str, str], ...]
    refs: tuple[str, ...]
    line: int
    column: int = 0

    @property
    def key(self) -> str:
        return f"prefer:{self.priority}:{self.group}:{self.target}:{self.params}"


@dataclass
class CompiledPlan:
    covers: list[CoverRule] = field(default_factory=list)
    disjoints: list[DisjointRule] = field(default_factory=list)
    duplicates: list[DuplicateRule] = field(default_factory=list)
    relations: list[RelationRule] = field(default_factory=list)
    limits: list[LimitRule] = field(default_factory=list)
    preferences: list[PreferRule] = field(default_factory=list)
    requirements: list = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)

    def by_group(self) -> dict[str, list]:
        out: dict[str, list] = {}
        for item in self.requirements:
            out.setdefault(item.group, []).append(item)
        return out

    @classmethod
    def from_requirements(cls, rules, preferences=None) -> "CompiledPlan":
        """只保留部分强制规则时，按类型重建各处索引。"""
        plan = cls(requirements=list(rules),
                   preferences=list(preferences or ()))
        for rule in plan.requirements:
            if isinstance(rule, CoverRule):
                plan.covers.append(rule)
            elif isinstance(rule, DisjointRule):
                plan.disjoints.append(rule)
            elif isinstance(rule, DuplicateRule):
                plan.duplicates.append(rule)
            elif isinstance(rule, RelationRule):
                plan.relations.append(rule)
            elif isinstance(rule, LimitRule):
                plan.limits.append(rule)
        return plan

    def restrict(self, rules) -> "CompiledPlan":
        kept = set(id(rule) for rule in rules)
        return CompiledPlan.from_requirements(
            [rule for rule in self.requirements if id(rule) in kept],
            [rule for rule in self.preferences],
        )


def _origins(scope: Scope | None) -> tuple[Origin, ...]:
    return () if scope is None else (scope.origin,)


def compile_plan(program: ast.Program, resolution: Resolution,
                 data: PlanInput) -> CompiledPlan:
    plan = CompiledPlan()
    plan.diagnostics.extend(resolution.diagnostics)
    for expansion in resolution.expanded:
        statement = expansion.statement
        scope = expansion.scope
        if isinstance(statement, ast.Cover):
            rule = CoverRule(
                group=str(scope.name) if scope else statement.group.qualified,
                count=statement.count, basis=statement.basis,
                refs=scope.refs if scope else (),
                line=statement.line, sites=expansion.call_sites,
                bindings=expansion.bindings, fragment=expansion.fragment,
                fragment_line=expansion.fragment_line,
                origins=_origins(scope),
            )
            plan.covers.append(rule)
            plan.requirements.append(rule)
        elif isinstance(statement, ast.Disjoint):
            rule = DisjointRule(
                group=str(scope.name) if scope else statement.group.qualified,
                dimension=statement.key,
                refs=scope.refs if scope else (),
                line=statement.line, sites=expansion.call_sites,
                bindings=expansion.bindings, fragment=expansion.fragment,
                fragment_line=expansion.fragment_line,
                origins=_origins(scope),
            )
            plan.disjoints.append(rule)
            plan.requirements.append(rule)
        elif isinstance(statement, ast.Duplicates):
            rule = DuplicateRule(
                group=str(scope.name) if scope else statement.group.qualified,
                count=statement.count, basis=statement.basis,
                refs=scope.refs if scope else (),
                line=statement.line, sites=expansion.call_sites,
                bindings=expansion.bindings, fragment=expansion.fragment,
                fragment_line=expansion.fragment_line,
                origins=_origins(scope),
            )
            plan.duplicates.append(rule)
            plan.requirements.append(rule)
        elif isinstance(statement, (ast.Separate, ast.Reuse)):
            second = expansion.second
            rule = RelationRule(
                kind="separate" if isinstance(statement, ast.Separate) else "reuse",
                left=str(scope.name) if scope else statement.left.qualified,
                right=str(second.name) if second else statement.right.qualified,
                left_refs=scope.refs if scope else (),
                right_refs=second.refs if second else (),
                line=statement.line, sites=expansion.call_sites,
                bindings=expansion.bindings, fragment=expansion.fragment,
                fragment_line=expansion.fragment_line,
                origins=_origins(scope) + _origins(second),
            )
            plan.relations.append(rule)
            plan.requirements.append(rule)
        elif isinstance(statement, ast.Limit):
            rule = LimitRule(
                resource=statement.resource, amount=statement.amount,
                unit=statement.unit,
                group=str(scope.name) if scope else None,
                refs=scope.refs if scope else (),
                line=statement.line, dimension=statement.dimension,
            )
            plan.limits.append(rule)
            plan.requirements.append(rule)
            if rule.unit_problem:
                plan.diagnostics.append(Diagnostic(
                    code="unit-mismatch", message=rule.unit_problem,
                    line=statement.line, column=statement.column,
                    minimal=frozenset({rule.key}),
                ))
            if rule.amount <= 0:
                plan.diagnostics.append(Diagnostic(
                    code="rule-inconsistent",
                    message=f"负担上限 {rule.resource!r} 被设为 {rule.amount}，任何取样都无法满足",
                    line=statement.line, column=statement.column,
                    minimal=frozenset({rule.key}),
                ))
        elif isinstance(statement, ast.Prefer):
            rule = PreferRule(
                priority=statement.priority,
                group=str(scope.name) if scope else None,
                target=statement.target, params=statement.params,
                refs=scope.refs if scope else (),
                line=statement.line, column=statement.column,
            )
            plan.preferences.append(rule)
    _check_rule_pairs(plan)
    _check_relations(plan)
    _check_preferences(plan)
    return plan


# ---------------------------------------------------------------------------
# 与候选数量无关的语义冲突
# ---------------------------------------------------------------------------

def _check_rule_pairs(plan: CompiledPlan):
    for disjoint in plan.disjoints:
        for cover in plan.covers:
            if cover.group != disjoint.group:
                continue
            if cover.dimension != disjoint.dimension:
                continue
            if cover.count >= 2:
                plan.diagnostics.append(Diagnostic(
                    code="rule-inconsistent",
                    message=(f"组 {cover.group!r} 一方面要求覆盖 {cover.count} 个不同 "
                             f"{cover.dimension}，另一方面又要求同一 {cover.dimension} "
                             "至多一个来源；两条强制要求在同一组内无法同时成立"),
                    line=cover.line, sites=cover.sites, fragment=cover.fragment,
                    fragment_line=cover.fragment_line, bindings=cover.bindings,
                    origins=cover.origins,
                    minimal=frozenset({cover.key, disjoint.key}),
                ))
        for duplicate in plan.duplicates:
            if duplicate.group != disjoint.group:
                continue
            if disjoint.dimension in ("laboratory", "lab") and duplicate.count >= 2:
                plan.diagnostics.append(Diagnostic(
                    code="rule-inconsistent",
                    message=(f"组 {duplicate.group!r} 要求同一候选在 {duplicate.count} 家不同"
                             "实验室各留一份，却又要求实验室维度至多一个来源"),
                    line=duplicate.line, sites=duplicate.sites,
                    fragment=duplicate.fragment, fragment_line=duplicate.fragment_line,
                    bindings=duplicate.bindings, origins=duplicate.origins,
                    minimal=frozenset({duplicate.key, disjoint.key}),
                ))
    # 同一组内两条去重要求压在同一个维度上，而组里仍可能有多个可取候选：
    # 这不是冲突，只有“同一维度至多一个”与“该维度至少 N>1”才是冲突，上面已覆盖。
    # 覆盖要求之间、双份要求之间、覆盖与双份之间在候选足够时都可同时成立。
    for duplicate in plan.duplicates:
        for cover in plan.covers:
            if cover.group != duplicate.group:
                continue
            # 覆盖要求实验室数 N，双份只选出 1 个候选放进 count 家实验室：
            # 当 count < N 时，双份本身不足以满足覆盖，需要额外的候选。
            # 这只说明“两条要求必须一起考虑”，不是不可同时成立。
            if (cover.dimension in ("laboratory", "lab")
                    and duplicate.dimension in ("laboratory", "lab")
                    and duplicate.count < cover.count):
                plan.diagnostics.append(Diagnostic(
                    code="requirements-interlock",
                    severity="warning",
                    message=(f"组 {cover.group!r} 要求覆盖 {cover.count} 家实验室，"
                             f"而同一候选的双份留样只提供 {duplicate.count} 家；"
                             "这两条必须一起满足，不能把双份当成覆盖"),
                    line=cover.line, sites=cover.sites, fragment=cover.fragment,
                    fragment_line=cover.fragment_line, bindings=cover.bindings,
                    origins=cover.origins,
                    minimal=frozenset({cover.key, duplicate.key}),
                ))


def _check_relations(plan: CompiledPlan):
    for rule in plan.relations:
        if rule.left == rule.right:
            plan.diagnostics.append(Diagnostic(
                code="rule-inconsistent",
                message=(f"{rule.kind} 关系两侧都是组 {rule.left!r}；"
                         "同一组不能要求与自身分开或复用"),
                line=rule.line, sites=rule.sites, fragment=rule.fragment,
                fragment_line=rule.fragment_line, bindings=rule.bindings,
                origins=rule.origins, minimal=frozenset({rule.key}),
            ))
    for left in plan.relations:
        for right in plan.relations:
            if left is right or left.kind == right.kind:
                continue
            if {left.left, left.right} == {right.left, right.right}:
                plan.diagnostics.append(Diagnostic(
                    code="rule-inconsistent",
                    message=(f"同一对组 {left.left!r} 与 {left.right!r} 既被要求分开取样，"
                             "又被允许复用同一份实物"),
                    line=right.line, sites=right.sites, fragment=right.fragment,
                    fragment_line=right.fragment_line, bindings=right.bindings,
                    origins=right.origins,
                    minimal=frozenset({left.key, right.key}),
                ))


def _check_preferences(plan: CompiledPlan):
    for rule in plan.preferences:
        if rule.target == "cover" and rule.group is not None:
            matching = [c for c in plan.covers if c.group == rule.group]
            if not matching:
                plan.diagnostics.append(Diagnostic(
                    code="preference-without-rule",
                    message=(f"可选目标 {rule.group!r} 的覆盖没有对应的强制规则；"
                             "可选目标只能细化已有要求，不能替代强制覆盖"),
                    severity="warning",
                    line=rule.line, column=rule.column,
                    minimal=frozenset({rule.key}),
                ))
