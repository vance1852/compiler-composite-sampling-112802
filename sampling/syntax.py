"""计划源码的抽象语法树。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# ---------------------------------------------------------------------------
# 选择条件
# ---------------------------------------------------------------------------

class Expr:
    line: int


@dataclass(frozen=True)
class Field(Expr):
    name: str
    line: int = 0


@dataclass(frozen=True)
class Literal(Expr):
    value: Any
    line: int = 0


@dataclass(frozen=True)
class Compare(Expr):
    left: Expr
    op: str
    right: Expr
    line: int = 0


@dataclass(frozen=True)
class BoolOp(Expr):
    op: str            # and | or
    items: tuple[Expr, ...]
    line: int = 0


@dataclass(frozen=True)
class NotOp(Expr):
    item: Expr
    line: int = 0


# ---------------------------------------------------------------------------
# 组与语句
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class GroupRef:
    """组引用：``name`` 是裸名，或 ``depot::name`` 的限定名。"""

    name: str
    depot: str | None = None
    line: int = 0
    column: int = 0

    @property
    def qualified(self) -> str:
        return f"{self.depot}::{self.name}" if self.depot else self.name

    def __str__(self) -> str:
        return self.qualified


@dataclass(frozen=True)
class GroupDecl:
    name: str
    selector: str
    predicate: Expr | None
    line: int
    column: int = 0


@dataclass(frozen=True)
class Cover:
    group: GroupRef
    count: int
    basis: str
    line: int
    column: int = 0


@dataclass(frozen=True)
class Disjoint:
    group: GroupRef
    key: str
    line: int
    column: int = 0


@dataclass(frozen=True)
class Duplicates:
    group: GroupRef
    count: int
    basis: str
    line: int
    column: int = 0


@dataclass(frozen=True)
class Separate:
    left: GroupRef
    right: GroupRef
    line: int
    column: int = 0


@dataclass(frozen=True)
class Reuse:
    left: GroupRef
    right: GroupRef
    line: int
    column: int = 0


@dataclass(frozen=True)
class Limit:
    resource: str
    dimension: str
    amount: int
    unit: str
    group: GroupRef | None
    line: int
    column: int = 0


@dataclass(frozen=True)
class Prefer:
    priority: int
    group: GroupRef | None
    target: str            # cover | keep | minimize | ...
    params: tuple[tuple[str, str], ...]
    line: int
    column: int = 0


@dataclass(frozen=True)
class Use:
    fragment: str
    argument: GroupRef
    line: int
    column: int = 0


Statement = Cover | Disjoint | Duplicates | Separate | Reuse | Limit | Prefer | Use


@dataclass(frozen=True)
class Fragment:
    name: str
    params: tuple[str, ...]
    body: tuple[Statement, ...]
    line: int
    column: int = 0


@dataclass
class Program:
    groups: list[GroupDecl] = field(default_factory=list)
    fragments: dict[str, Fragment] = field(default_factory=dict)
    statements: list[Statement] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
