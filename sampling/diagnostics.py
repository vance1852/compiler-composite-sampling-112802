"""错误诊断、来源定位与冲突核心的统一表示。

任何一行诊断都带有：

* ``code`` / ``severity`` / ``message``；
* ``location``（行号、列号、片段定义位置、引用位置）；
* ``bindings``（片段形参 -> 本次调用实际绑定的组名）；
* ``origins``（相关候选样本的来处，例如 ``D1::rain``）；
* ``minimal``（该诊断所依据的最小原因集合）。

同等诊断去重时使用 ``dedupe_key``：同一个模板展开出来的相同问题只报一次。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable


@dataclass(frozen=True)
class Location:
    line: int
    column: int = 0

    def __str__(self) -> str:
        return f"第 {self.line} 行" if not self.column else f"第 {self.line} 行第 {self.column} 列"


@dataclass(frozen=True)
class Origin:
    """候选组的来处：来自输入数据，或来自某站目录 ``D1::rain``。"""

    group: str
    source: str = "input"
    line: int | None = None

    def __str__(self) -> str:
        if self.source == "input":
            return f"输入数据中的 {self.group}"
        return f"{self.source} 的 {self.group}（第 {self.line} 行）"


@dataclass
class Diagnostic:
    code: str
    message: str
    severity: str = "error"
    line: int | None = None
    column: int = 0
    fragment: str | None = None
    fragment_line: int | None = None
    sites: tuple[str, ...] = ()
    bindings: tuple[tuple[str, str], ...] = ()
    origins: tuple[Origin, ...] = ()
    minimal: frozenset = frozenset()
    details: dict = field(default_factory=dict)

    @property
    def is_error(self) -> bool:
        return self.severity == "error"

    def location_text(self) -> str:
        parts = []
        if self.line is not None:
            parts.append(str(Location(self.line, self.column)))
        if self.fragment:
            where = self.fragment
            if self.sites:
                where += " → " + ", ".join(self.sites)
            if self.fragment_line is not None:
                where += f"（定义于第 {self.fragment_line} 行）"
            parts.append(f"片段 {where}")
        return "；".join(parts)

    def dedupe_key(self):
        return (self.code, self.line, self.column, self.fragment, self.sites,
                self.bindings, tuple(str(o) for o in self.origins), self.message)

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "line": self.line,
            "column": self.column,
            "fragment": self.fragment,
            "fragment_line": self.fragment_line,
            "sites": list(self.sites),
            "bindings": dict(self.bindings),
            "origins": [str(o) for o in self.origins],
            "minimal": sorted(self.minimal, key=str),
        }

    def render(self) -> str:
        label = "错误" if self.is_error else "警告"
        where = self.location_text()
        head = f"[{self.code}] {label}：{self.message}"
        return head + (f"（{where}）" if where else "")


def unique(diagnostics: Iterable[Diagnostic]) -> list[Diagnostic]:
    """按 ``dedupe_key`` 保持首次出现顺序去重。"""
    seen = set()
    out = []
    for item in diagnostics:
        key = item.dedupe_key()
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out
