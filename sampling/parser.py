"""计划源码的词法与语法分析。

语法（每行一条顶层语句，``fragment`` 花括号内可用换行或 ``;`` 分隔）::

    group rain = lot where risk == "high"
    require rain cover 2 distinct supplier
    require rain disjoint by route_day
    require rain duplicates 2 distinct laboratory
    limit field-team total 5 scoop
    prefer 1 rain cover coastal
    prefer 2 keep previous assignment
    fragment duplicate_check(G) { require G duplicates 2 distinct laboratory }
    use duplicate_check(D1::rain)

``#`` 或 ``//`` 起注释。标识符区分大小写；``::`` 之前的名字是站名。
"""

from __future__ import annotations

from dataclasses import dataclass

from . import syntax as ast
from .diagnostics import Diagnostic


class ParseError(Exception):
    pass


@dataclass(frozen=True)
class Token:
    kind: str          # IDENT | NUMBER | STRING | OP | NEWLINE | EOF
    value: object
    line: int
    column: int


_OPERATORS = ("::", "==", "!=", ">=", "<=", ">", "<", "=", "{", "}", "(", ")",
              ",", ";", "+", "-", "*", "/")
_RESERVED = {"group", "fragment", "use", "require", "limit", "prefer",
             "cover", "disjoint", "duplicates", "where", "by", "distinct",
             "total", "at", "keep", "previous", "assignment", "minimize",
             "and", "or", "not", "true", "false", "in", "of", "per"}


def tokenize(text: str) -> list[Token]:
    tokens: list[Token] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw
        column = 0
        length = len(line)
        while column < length:
            char = line[column]
            if char in " \t\r":
                column += 1
                continue
            if char == "#" or line.startswith("//", column):
                break
            if char == '"':
                end = column + 1
                value = []
                while end < length and line[end] != '"':
                    if line[end] == "\\" and end + 1 < length:
                        end += 1
                    value.append(line[end])
                    end += 1
                if end >= length:
                    raise ParseError(f"第 {number} 行字符串没有收尾引号")
                tokens.append(Token("STRING", "".join(value), number, column + 1))
                column = end + 1
                continue
            if char.isdigit():
                end = column
                while end < length and line[end].isdigit():
                    end += 1
                tokens.append(Token("NUMBER", int(line[column:end]), number, column + 1))
                column = end
                continue
            if char.isalpha() or char == "_":
                end = column
                while end < length:
                    if line[end].isalnum() or line[end] == "_":
                        end += 1
                        continue
                    # 资源名允许内部连字符（field-team）；减号不用于表达式
                    if line[end] == "-" and end + 1 < length and (
                            line[end + 1].isalnum() or line[end + 1] == "_"):
                        end += 1
                        continue
                    break
                word = line[column:end]
                tokens.append(Token("IDENT", word, number, column + 1))
                column = end
                continue
            for op in _OPERATORS:
                if line.startswith(op, column):
                    tokens.append(Token("OP", op, number, column + 1))
                    column += len(op)
                    break
            else:
                raise ParseError(f"第 {number} 行第 {column + 1} 列无法识别的字符 {char!r}")
        tokens.append(Token("NEWLINE", None, number, length + 1))
    tokens.append(Token("EOF", None, len(text.splitlines()) + 1, 1))
    return tokens


class Parser:
    def __init__(self, tokens: list[Token], source_lines: list[str]):
        self.tokens = tokens
        self.pos = 0
        self.lines = source_lines
        self.diagnostics: list[Diagnostic] = []

    # -- 基础操作 --------------------------------------------------------
    def peek(self, offset: int = 0) -> Token:
        index = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[index]

    def advance(self) -> Token:
        token = self.tokens[self.pos]
        if token.kind != "EOF":
            self.pos += 1
        return token

    def skip_newlines(self):
        while self.peek().kind == "NEWLINE":
            self.advance()

    def error(self, token: Token, message: str):
        raise ParseError(f"第 {token.line} 行第 {token.column} 列：{message}")

    def expect_ident(self, what: str) -> Token:
        token = self.peek()
        if token.kind != "IDENT":
            self.error(token, f"此处需要{what}")
        return self.advance()

    def expect_op(self, value: str):
        token = self.peek()
        if token.kind != "OP" or token.value != value:
            self.error(token, f"此处需要 {value!r}")
        return self.advance()

    def at_keyword(self, word: str) -> bool:
        token = self.peek()
        return token.kind == "IDENT" and token.value == word

    def keyword(self, word: str) -> Token:
        if not self.at_keyword(word):
            self.error(self.peek(), f"此处需要 {word!r}")
        return self.advance()

    def accept_keyword(self, word: str) -> Token | None:
        if self.at_keyword(word):
            return self.advance()
        return None

    def end_statement(self):
        token = self.peek()
        if token.kind in ("NEWLINE", "EOF"):
            return
        if token.kind == "OP" and token.value == ";":
            self.advance()
            return
        if token.kind == "OP" and token.value == "}":
            return
        self.error(token, "语句末尾还有多余内容")

    # -- 表达式 ----------------------------------------------------------
    def parse_expr(self) -> ast.Expr:
        return self.parse_or()

    def parse_or(self) -> ast.Expr:
        items = [self.parse_and()]
        while self.accept_keyword("or"):
            items.append(self.parse_and())
        if len(items) == 1:
            return items[0]
        return ast.BoolOp(op="or", items=tuple(items), line=items[0].line)

    def parse_and(self) -> ast.Expr:
        items = [self.parse_not()]
        while self.accept_keyword("and"):
            items.append(self.parse_not())
        if len(items) == 1:
            return items[0]
        return ast.BoolOp(op="and", items=tuple(items), line=items[0].line)

    def parse_not(self) -> ast.Expr:
        token = self.accept_keyword("not")
        if token is not None:
            return ast.NotOp(item=self.parse_not(), line=token.line)
        return self.parse_comparison()

    def parse_comparison(self) -> ast.Expr:
        left = self.parse_primary()
        token = self.peek()
        if token.kind == "OP" and token.value in ("==", "!=", ">=", "<=", ">", "<"):
            self.advance()
            right = self.parse_primary()
            return ast.Compare(left=left, op=str(token.value), right=right,
                               line=token.line)
        return left

    def parse_primary(self) -> ast.Expr:
        token = self.peek()
        if token.kind == "OP" and token.value == "(":
            self.advance()
            inner = self.parse_expr()
            self.expect_op(")")
            return inner
        if token.kind == "STRING":
            self.advance()
            return ast.Literal(value=str(token.value), line=token.line)
        if token.kind == "NUMBER":
            self.advance()
            return ast.Literal(value=int(token.value), line=token.line)
        if token.kind == "IDENT":
            if token.value in ("true", "false"):
                self.advance()
                return ast.Literal(value=token.value == "true", line=token.line)
            self.advance()
            return ast.Field(name=str(token.value), line=token.line)
        self.error(token, "此处需要一个字段、字面量或括号表达式")
        raise AssertionError

    # -- 程序 ------------------------------------------------------------
    def parse_program(self) -> ast.Program:
        program = ast.Program(lines=list(self.lines))
        seen_groups: dict[str, ast.GroupDecl] = {}
        while True:
            self.skip_newlines()
            token = self.peek()
            if token.kind == "EOF":
                break
            if token.kind != "IDENT":
                self.error(token, "语句应以 group / fragment / use / require / limit / prefer 开头")
            word = token.value
            if word == "group":
                decl = self.parse_group()
                if decl.name in seen_groups:
                    first = seen_groups[decl.name]
                    self.diagnostics.append(Diagnostic(
                        code="duplicate-group",
                        message=f"组名 {decl.name!r} 已在第 {first.line} 行定义，名称作用域内不能重名",
                        line=decl.line, column=decl.column,
                        details={"first_line": first.line},
                    ))
                else:
                    seen_groups[decl.name] = decl
                    program.groups.append(decl)
            elif word == "fragment":
                fragment = self.parse_fragment()
                if fragment.name in program.fragments:
                    first = program.fragments[fragment.name]
                    self.diagnostics.append(Diagnostic(
                        code="duplicate-fragment",
                        message=f"片段名 {fragment.name!r} 已在第 {first.line} 行定义",
                        line=fragment.line, column=fragment.column,
                    ))
                else:
                    program.fragments[fragment.name] = fragment
            else:
                program.statements.append(self.parse_statement())
            self.end_statement()
        return program

    def parse_group(self) -> ast.GroupDecl:
        self.keyword("group")
        name = self.expect_ident("组名")
        self.expect_op("=")
        selector = self.expect_ident("选择域（如 lot）")
        predicate = None
        if self.accept_keyword("where"):
            predicate = self.parse_expr()
        return ast.GroupDecl(name=str(name.value), selector=str(selector.value),
                             predicate=predicate, line=name.line, column=name.column)

    def parse_fragment(self) -> ast.Fragment:
        self.keyword("fragment")
        name = self.expect_ident("片段名")
        self.expect_op("(")
        params: list[str] = []
        if not (self.peek().kind == "OP" and self.peek().value == ")"):
            while True:
                param = self.expect_ident("片段形参")
                params.append(str(param.value))
                if self.peek().kind == "OP" and self.peek().value == ",":
                    self.advance()
                    continue
                break
        self.expect_op(")")
        self.expect_op("{")
        body: list[ast.Statement] = []
        if self.peek().kind == "NEWLINE":
            self.advance()
        while True:
            while self.peek().kind == "NEWLINE" or (self.peek().kind == "OP"
                                                     and self.peek().value == ";"):
                self.advance()
            if self.peek().kind == "OP" and self.peek().value == "}":
                self.advance()
                break
            if self.peek().kind == "EOF":
                self.error(self.peek(), f"片段 {name.value!r} 缺少收尾的 }}")
            body.append(self.parse_statement())
            token = self.peek()
            if token.kind == "OP" and token.value in (";", "}"):
                continue
            if token.kind == "NEWLINE":
                continue
            self.error(token, "片段语句之间应以换行或 ; 分隔")
        return ast.Fragment(name=str(name.value), params=tuple(params),
                            body=tuple(body), line=name.line, column=name.column)

    def parse_statement(self, allow_use: bool = True) -> ast.Statement:
        token = self.peek()
        if token.kind != "IDENT":
            self.error(token, "此处需要一条语句")
        word = token.value
        if word == "require":
            return self.parse_require()
        if word == "limit":
            return self.parse_limit()
        if word == "prefer":
            return self.parse_prefer()
        if word == "use" and allow_use:
            return self.parse_use()
        self.error(token, f"未知语句 {word!r}" if word != "use" else "片段内不能再声明 use")
        raise AssertionError

    def parse_group_ref(self) -> ast.GroupRef:
        first = self.expect_ident("组名")
        if self.peek().kind == "OP" and self.peek().value == "::":
            self.advance()
            second = self.expect_ident("组名")
            return ast.GroupRef(name=str(second.value), depot=str(first.value),
                                line=first.line, column=first.column)
        return ast.GroupRef(name=str(first.value), line=first.line, column=first.column)

    def parse_require(self) -> ast.Statement:
        start = self.keyword("require")
        group = self.parse_group_ref()
        if self.accept_keyword("cover"):
            count = self.expect_number()
            basis = self.parse_basis()
            return ast.Cover(group=group, count=count, basis=basis,
                             line=start.line, column=start.column)
        if self.accept_keyword("disjoint"):
            self.keyword("by")
            key = self.expect_ident("去重维度")
            return ast.Disjoint(group=group, key=str(key.value),
                                line=start.line, column=start.column)
        if self.accept_keyword("duplicates"):
            count = self.expect_number()
            basis = self.parse_basis()
            return ast.Duplicates(group=group, count=count, basis=basis,
                                  line=start.line, column=start.column)
        if self.accept_keyword("separate"):
            other = self.parse_group_ref()
            return ast.Separate(left=group, right=other,
                                line=start.line, column=start.column)
        if self.accept_keyword("reuse"):
            other = self.parse_group_ref()
            return ast.Reuse(left=group, right=other,
                             line=start.line, column=start.column)
        self.error(self.peek(), "require 之后需要 cover / disjoint / duplicates / separate / reuse")

    def expect_number(self) -> int:
        token = self.peek()
        if token.kind != "NUMBER":
            self.error(token, "此处需要正整数")
        if int(token.value) <= 0:
            self.error(token, "数量必须为正整数")
        return int(self.advance().value)

    def parse_basis(self) -> str:
        token = self.peek()
        if token.kind != "IDENT":
            return "candidate"
        if token.value == "distinct":
            self.advance()
            field = self.expect_ident("去重维度")
            return f"distinct:{field.value}"
        if token.value in ("candidate", "lot", "sample"):
            return str(self.advance().value)
        return "candidate"

    def parse_limit(self) -> ast.Statement:
        start = self.keyword("limit")
        resource = self.expect_ident("资源名")
        group = None
        if not (self.peek().kind == "IDENT" and self.peek().value in ("total", "at")):
            group = self.parse_group_ref()
        if self.accept_keyword("at"):
            amount = self.expect_number()
            unit = self.parse_unit("scoop")
            return ast.Limit(resource=str(resource.value), dimension="at", amount=amount,
                             unit=unit, group=group, line=start.line, column=start.column)
        self.keyword("total")
        amount = self.expect_number()
        unit = self.parse_unit("scoop")
        return ast.Limit(resource=str(resource.value), dimension="total", amount=amount,
                         unit=unit, group=group, line=start.line, column=start.column)

    def parse_unit(self, default: str) -> str:
        token = self.peek()
        if token.kind != "IDENT":
            return default
        known = {"scoop", "scoops", "sample", "samples", "lab", "labs",
                 "duplicate", "duplicates", "shift", "shifts"}
        if token.value not in known:
            return default
        self.advance()
        word = str(token.value)
        if word.endswith("s"):
            word = word[:-1]
        return word

    def parse_prefer(self) -> ast.Statement:
        start = self.keyword("prefer")
        priority_token = self.peek()
        if priority_token.kind != "NUMBER":
            self.error(priority_token, "prefer 之后需要优先数字（越小越优先）")
        priority = int(self.advance().value)
        params: list[tuple[str, str]] = []
        group = None
        target = ""
        if self.accept_keyword("keep"):
            target = "keep"
            while self.peek().kind == "IDENT":
                params.append(("word", str(self.advance().value)))
        elif self.accept_keyword("minimize"):
            target = "minimize"
            resource = self.expect_ident("资源名")
            params.append(("resource", str(resource.value)))
            unit = "scoop"
            if self.peek().kind == "IDENT" and self.peek().value in ("scoop", "sample"):
                unit = str(self.advance().value)
            params.append(("unit", unit))
        else:
            group = self.parse_group_ref()
            if self.accept_keyword("cover"):
                target = "cover"
                while self.peek().kind == "IDENT":
                    params.append(("field", str(self.advance().value)))
            elif self.accept_keyword("minimize"):
                target = "minimize"
                resource = self.expect_ident("资源名")
                params.append(("resource", str(resource.value)))
            else:
                self.error(self.peek(), "prefer 目标需要 cover / minimize / keep ...")
        return ast.Prefer(priority=priority, group=group, target=target,
                          params=tuple(params), line=start.line, column=start.column)

    def parse_use(self) -> ast.Use:
        start = self.keyword("use")
        name = self.expect_ident("片段名")
        self.expect_op("(")
        argument = self.parse_group_ref()
        self.expect_op(")")
        return ast.Use(fragment=str(name.value), argument=argument,
                       line=start.line, column=start.column)


def parse(source: str) -> tuple[ast.Program, list[Diagnostic]]:
    lines = source.splitlines()
    try:
        tokens = tokenize(source)
    except ParseError as exc:
        return ast.Program(lines=lines), [Diagnostic(
            code="parse-error", message=str(exc), line=_line_from_message(str(exc)))]
    parser = Parser(tokens, lines)
    try:
        program = parser.parse_program()
    except ParseError as exc:
        message = str(exc)
        line = _line_from_message(message)
        return ast.Program(lines=lines), parser.diagnostics + [Diagnostic(
            code="parse-error", message=message, line=line)]
    return program, parser.diagnostics


def _line_from_message(message: str) -> int | None:
    import re
    match = re.search(r"第 (\d+) 行", message)
    return int(match.group(1)) if match else None
