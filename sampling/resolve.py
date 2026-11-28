"""名称解析：把语句里的组引用绑定到具体的候选集合。

关键约定：

* 裸名组（``rain``）由 ``group`` 定义 + 候选选择条件得到，所有站点共享；
  片段内部出现的裸名形参（``G``）只在本片段这次调用中绑定，不随其他站
  恰好同名的组变化。
* 限定名（``D1::rain``）使用该站 ``depot_catalogs`` 的局部候选目录。
* 未定义的片段、缺少目录、目录里没有组、重复组成员，都在这里报出。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import syntax as ast
from .diagnostics import Diagnostic, Origin
from .model import PlanInput


@dataclass(frozen=True)
class Scope:
    """一个组的求值结果。"""

    name: str                       # 展示名，例如 rain 或 D1::rain
    selector: str
    refs: tuple[str, ...]           # 去重后的候选号
    raw_refs: tuple[str, ...]       # 目录原样（含重复）
    origin: Origin
    duplicates: tuple[str, ...] = ()
    definition_line: int | None = None
    predicate_text: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.refs


@dataclass
class Resolution:
    scopes: dict[str, Scope] = field(default_factory=dict)     # 引用文本 -> 作用域
    fragments: dict[str, ast.Fragment] = field(default_factory=dict)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    # 片段调用展开出的具体语句: (statement, scope, call_site, bindings, fragment)
    expanded: list["Expansion"] = field(default_factory=list)


@dataclass(frozen=True)
class Expansion:
    statement: ast.Statement
    scope: Scope | None
    call_sites: tuple[str, ...]
    bindings: tuple[tuple[str, str], ...]
    fragment: str | None = None
    fragment_line: int | None = None
    line: int | None = None
    second: Scope | None = None


def _predicate_text(expr: ast.Expr | None) -> str:
    if expr is None:
        return ""
    if isinstance(expr, ast.Field):
        return expr.name
    if isinstance(expr, ast.Literal):
        return repr(expr.value)
    if isinstance(expr, ast.Compare):
        return f"{_predicate_text(expr.left)} {expr.op} {_predicate_text(expr.right)}"
    if isinstance(expr, ast.BoolOp):
        joiner = f" {expr.op} "
        return joiner.join(_predicate_text(item) for item in expr.items)
    if isinstance(expr, ast.NotOp):
        return "not " + _predicate_text(expr.item)
    return "?"


def evaluate(expr: ast.Expr | None, candidate) -> bool:
    """在单个候选上求值选择条件。"""
    if expr is None:
        return True
    if isinstance(expr, ast.Literal):
        return bool(expr.value)
    if isinstance(expr, ast.Field):
        return bool(_field(candidate, expr.name))
    if isinstance(expr, ast.NotOp):
        return not evaluate(expr.item, candidate)
    if isinstance(expr, ast.BoolOp):
        values = [evaluate(item, candidate) for item in expr.items]
        return all(values) if expr.op == "and" else any(values)
    if isinstance(expr, ast.Compare):
        left = _value(expr.left, candidate)
        right = _value(expr.right, candidate)
        return _compare(left, expr.op, right)
    raise ValueError(f"无法求值的条件 {expr!r}")


def _field(candidate, name: str):
    aliases = {
        "lot": candidate.ref,
        "supplier": candidate.supplier,
        "route_day": candidate.route_day,
        "risk": candidate.risk,
        "category": candidate.category,
        "coastal": candidate.coastal,
        "scoops": candidate.scoops,
    }
    if name in aliases:
        return aliases[name]
    raise KeyError(name)


def _value(expr: ast.Expr, candidate):
    if isinstance(expr, ast.Field):
        return _field(candidate, expr.name)
    if isinstance(expr, ast.Literal):
        return expr.value
    raise ValueError(f"比较式一侧必须是字段或字面量：{expr!r}")


def _compare(left, op: str, right) -> bool:
    if op == "==":
        return left == right
    if op == "!=":
        return left != right
    if op == ">":
        return left > right
    if op == ">=":
        return left >= right
    if op == "<":
        return left < right
    if op == "<=":
        return left <= right
    raise ValueError(op)


class Resolver:
    def __init__(self, program: ast.Program, data: PlanInput):
        self.program = program
        self.data = data
        self.result = Resolution()
        self.groups = {decl.name: decl for decl in program.groups}
        self.result.fragments = dict(program.fragments)

    # -- 组作用域 --------------------------------------------------------
    def resolve_group(self, ref: ast.GroupRef, context: dict[str, Scope] | None = None,
                      call_sites: tuple[str, ...] = (),
                      bindings: tuple[tuple[str, str], ...] = (),
                      fragment: str | None = None,
                      fragment_line: int | None = None) -> Scope:
        """把一个组引用求值成候选集合。

        ``context`` 是片段调用时的形参绑定：只包含本片段被传入的组，
        不会查全局同名组。
        """
        if context is not None and ref.name in context:
            return context[ref.name]
        text = ref.qualified
        if text in self.result.scopes:
            return self.result.scopes[text]

        if ref.depot is not None:
            scope = self._resolve_depot(ref, call_sites, bindings, fragment, fragment_line)
        elif ref.name in self.groups:
            scope = self._resolve_global(ref, call_sites, bindings, fragment, fragment_line)
        else:
            self.result.diagnostics.append(Diagnostic(
                code="unknown-group",
                message=f"组 {ref.name!r} 没有定义，也不是本片段调用的形参",
                line=ref.line, column=ref.column,
                fragment=fragment, fragment_line=fragment_line, sites=call_sites,
                bindings=bindings,
            ))
            scope = Scope(name=ref.name, selector="lot", refs=(), raw_refs=(),
                          origin=Origin(ref.name, "undefined"))
        self.result.scopes[text] = scope
        return scope

    def _resolve_global(self, ref: ast.GroupRef, call_sites, bindings,
                        fragment, fragment_line) -> Scope:
        decl = self.groups[ref.name]
        refs: list[str] = []
        for candidate in self.data.candidates.values():
            try:
                if evaluate(decl.predicate, candidate):
                    refs.append(candidate.ref)
            except KeyError as exc:
                self.result.diagnostics.append(Diagnostic(
                    code="unknown-field",
                    message=f"组 {decl.name!r} 的选择条件里没有字段 {exc.args[0]!r}",
                    line=decl.line, column=decl.column,
                ))
                break
        origin = Origin(decl.name, "program", decl.line)
        return Scope(name=decl.name, selector=decl.selector, refs=tuple(sorted(set(refs))),
                     raw_refs=tuple(refs), origin=origin,
                     definition_line=decl.line,
                     predicate_text=_predicate_text(decl.predicate))

    def _resolve_depot(self, ref: ast.GroupRef, call_sites, bindings,
                       fragment, fragment_line) -> Scope:
        depot = ref.depot
        definition_line = None
        catalog = self.data.catalogs.get(depot)
        if catalog is None:
            self.result.diagnostics.append(Diagnostic(
                code="unknown-depot",
                message=f"站点 {depot!r} 没有提交局部目录，无法为 {ref.qualified} 找到候选",
                line=ref.line, column=ref.column,
                fragment=fragment, fragment_line=fragment_line, sites=call_sites,
                bindings=bindings, origins=(Origin(ref.qualified, depot, ref.line),),
            ))
            return Scope(name=ref.qualified, selector="lot", refs=(), raw_refs=(),
                         origin=Origin(ref.qualified, depot, ref.line),
                         definition_line=definition_line)
        if ref.name not in catalog.groups:
            self.result.diagnostics.append(Diagnostic(
                code="unknown-group",
                message=f"站点 {depot!r} 的目录里没有组 {ref.name!r}",
                line=ref.line, column=ref.column,
                fragment=fragment, fragment_line=fragment_line, sites=call_sites,
                bindings=bindings, origins=(Origin(ref.qualified, depot, ref.line),),
            ))
            return Scope(name=ref.name, selector="lot", refs=(), raw_refs=(),
                         origin=Origin(ref.name, depot, ref.line))
        raw = catalog.groups[ref.name]
        seen = set()
        duplicates = []
        unique_refs = []
        for item in raw:
            if item in seen:
                duplicates.append(item)
                continue
            seen.add(item)
            unique_refs.append(item)
        missing = [item for item in unique_refs if item not in self.data.candidates]
        if missing:
            self.result.diagnostics.append(Diagnostic(
                code="unknown-candidate",
                message=f"{ref.qualified} 引用了输入中不存在的候选 {', '.join(missing)}",
                line=ref.line, column=ref.column,
                fragment=fragment, fragment_line=fragment_line, sites=call_sites,
                bindings=bindings, origins=(Origin(ref.qualified, depot, ref.line),),
            ))
        if duplicates:
            self.result.diagnostics.append(Diagnostic(
                code="duplicate-member",
                message=(f"{ref.qualified} 的候选组里有重复成员 {', '.join(sorted(set(duplicates)))}；"
                         "重复成员不代表更多独立来源，已按一次计"),
                severity="warning",
                line=ref.line, column=ref.column,
                fragment=fragment, fragment_line=fragment_line, sites=call_sites,
                bindings=bindings, origins=(Origin(ref.qualified, depot, ref.line),),
            ))
        return Scope(
            name=ref.qualified, selector="lot",
            refs=tuple(sorted(unique_refs)),
            raw_refs=tuple(raw),
            origin=Origin(ref.qualified, depot, ref.line),
            duplicates=tuple(sorted(set(duplicates))),
            definition_line=None,
            predicate_text="",
        )

    # -- 展开片段 --------------------------------------------------------
    def expand(self) -> Resolution:
        # 先求值所有具名组，保证未被引用的组也能发现选择条件里的字段错误
        for name in sorted(self.groups):
            self.resolve_group(ast.GroupRef(name=name, line=self.groups[name].line,
                                            column=self.groups[name].column))
        # 顶层语句
        for statement in self.program.statements:
            if isinstance(statement, ast.Use):
                self._expand_use(statement)
            elif isinstance(statement, (ast.Cover, ast.Disjoint, ast.Duplicates)):
                scope = self.resolve_group(statement.group)
                self.result.expanded.append(Expansion(
                    statement=statement, scope=scope, call_sites=(),
                    bindings=(), line=statement.line))
            elif isinstance(statement, ast.Limit):
                scope = None
                if statement.group is not None:
                    scope = self.resolve_group(statement.group)
                self.result.expanded.append(Expansion(
                    statement=statement, scope=scope, call_sites=(),
                    bindings=(), line=statement.line))
            elif isinstance(statement, ast.Prefer):
                scope = None
                if statement.group is not None:
                    scope = self.resolve_group(statement.group)
                self.result.expanded.append(Expansion(
                    statement=statement, scope=scope, call_sites=(),
                    bindings=(), line=statement.line))
            elif isinstance(statement, (ast.Separate, ast.Reuse)):
                left = self.resolve_group(statement.left)
                right = self.resolve_group(statement.right)
                self.result.expanded.append(Expansion(
                    statement=statement, scope=left, second=right, call_sites=(),
                    bindings=(), line=statement.line))
        return self.result

    def _expand_use(self, use: ast.Use):
        fragment = self.program.fragments.get(use.fragment)
        if fragment is None:
            self.result.diagnostics.append(Diagnostic(
                code="unknown-fragment",
                message=f"片段 {use.fragment!r} 没有定义",
                line=use.line, column=use.column,
                bindings=((use.fragment, use.argument.qualified),),
            ))
            return
        if len(fragment.params) != 1:
            self.result.diagnostics.append(Diagnostic(
                code="fragment-arity",
                message=(f"片段 {fragment.name!r} 声明了 {len(fragment.params)} 个形参，"
                         "本次调用只提供 1 个组"),
                line=use.line, column=use.column, fragment=fragment.name,
                fragment_line=fragment.line,
            ))
            return
        parameter = fragment.params[0]
        argument_scope = self.resolve_group(use.argument)
        context = {parameter: argument_scope}
        bindings = ((parameter, use.argument.qualified),)
        sites = (f"第 {use.line} 行 {use.fragment}({use.argument.qualified})",)
        if not argument_scope.refs:
            # 实参为空是这批候选的短缺，不是写错；后面求解器会给出最小原因
            self.result.diagnostics.append(Diagnostic(
                code="empty-argument",
                severity="warning",
                message=(f"片段 {fragment.name!r} 的实参 {use.argument.qualified} 没有可用候选，"
                         "片段内要求无法展开为任何任务"),
                line=use.line, column=use.column, fragment=fragment.name,
                fragment_line=fragment.line, sites=sites, bindings=bindings,
                origins=(argument_scope.origin,),
            ))
        self._expand_body(fragment, fragment.body, context, bindings, sites)

    def _expand_body(self, fragment: ast.Fragment, body, context, bindings, sites):
        for statement in body:
            if isinstance(statement, ast.Use):
                # 片段嵌套引用：形参仍只在本片段上下文中解析
                nested = self.program.fragments.get(statement.fragment)
                if nested is None:
                    self.result.diagnostics.append(Diagnostic(
                        code="unknown-fragment",
                        message=f"片段 {statement.fragment!r} 没有定义",
                        line=statement.line, column=statement.column,
                        fragment=fragment.name, fragment_line=fragment.line, sites=sites,
                        bindings=bindings,
                    ))
                    continue
                argument_scope = self.resolve_group(statement.argument, context=context,
                                                   call_sites=sites, bindings=bindings,
                                                   fragment=fragment.name,
                                                   fragment_line=fragment.line)
                if len(nested.params) != 1:
                    self.result.diagnostics.append(Diagnostic(
                        code="fragment-arity",
                        message=f"片段 {nested.name!r} 声明了 {len(nested.params)} 个形参，"
                                "本次调用只提供 1 个组",
                        line=statement.line, column=statement.column,
                        fragment=nested.name, fragment_line=nested.line, sites=sites,
                        bindings=bindings,
                    ))
                    continue
                nested_context = {nested.params[0]: argument_scope}
                nested_sites = sites + (f"第 {statement.line} 行 {nested.name}({statement.argument.qualified})",)
                self._expand_body(nested, nested.body, nested_context,
                                  bindings + ((nested.params[0], statement.argument.qualified),),
                                  nested_sites)
                continue
            scope = None
            ref = getattr(statement, "group", None)
            if ref is not None:
                scope = self.resolve_group(ref, context=context, call_sites=sites,
                                           bindings=bindings, fragment=fragment.name,
                                           fragment_line=fragment.line)
            second = None
            if isinstance(statement, (ast.Separate, ast.Reuse)):
                second = self.resolve_group(statement.right, context=context,
                                            call_sites=sites, bindings=bindings,
                                            fragment=fragment.name,
                                            fragment_line=fragment.line)
            self.result.expanded.append(Expansion(
                statement=statement, scope=scope, call_sites=sites,
                bindings=bindings, fragment=fragment.name,
                fragment_line=fragment.line, line=statement.line, second=second))


def resolve(program: ast.Program, data: PlanInput) -> Resolution:
    return Resolver(program, data).expand()
