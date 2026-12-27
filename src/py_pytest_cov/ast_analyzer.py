"""Zero-dependency Python 3.12+ executable statement, exclusion, and branch arc analyzer.

Uses stdlib ``compile()`` bytecode line tables, ``tokenize``, and ``ast`` to match
``coverage.py`` v7.x executable statements, multiline statement line mapping,
``exclude_lines`` block exclusions, and branch arc graphs without external dependencies.
"""

from __future__ import annotations

import ast
import dis
import io
import re
import tokenize
import types
from collections import defaultdict
from dataclasses import dataclass

from .models import (
    DEFAULT_EXCLUDE_LINES,
    DEFAULT_PARTIAL_ALWAYS,
    DEFAULT_PARTIAL_BRANCHES,
)

# Bytecode opcodes that do not represent executable user statements on their own.
_NON_STATEMENT_OPNAMES: frozenset[str] = frozenset({
    "RESUME",
    "CACHE",
    "EXTENDED_ARG",
    "NOP",
    "PUSH_NULL",
    "END_FOR",
    "POP_TOP",
})


@dataclass(frozen=True)
class SourceAnalysis:
    """Static executable statement and branch structure of a Python source file."""

    statements: frozenset[int]
    excluded: frozenset[int]
    line_map: dict[int, int]
    arcs: frozenset[tuple[int, int]]
    branch_lines: frozenset[int]
    exit_counts: dict[int, int]
    partial_excluded_lines: frozenset[int]
    is_non_executable: bool
    non_executable_reason: str = ""
    with_lines: frozenset[int] = frozenset()

    def map_line(self, lineno: int) -> int:
        """Map a physical line number to its canonical statement start line."""
        if lineno < 0:
            return lineno
        return self.line_map.get(lineno, lineno)


def _compile_regex_list(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    compiled: list[re.Pattern[str]] = []
    for p in patterns:
        if not p.strip():
            continue
        try:
            compiled.append(re.compile(p))
        except re.error:
            continue
    return tuple(compiled)


def _matches_any(line: str, regexes: tuple[re.Pattern[str], ...]) -> bool:
    return any(rx.search(line) is not None for rx in regexes)


def _iter_code_objects(code: types.CodeType) -> list[types.CodeType]:
    result: list[types.CodeType] = []
    stack: list[types.CodeType] = [code]
    while stack:
        current = stack.pop()
        # Python 3.14 PEP 649 emits deferred `__annotate__` code objects for
        # annotations; coverage.py excludes them from executable statements.
        if current.co_name == "__annotate__":
            continue
        result.append(current)
        for const in current.co_consts:
            if isinstance(const, types.CodeType):
                stack.append(const)
    return result


def _raw_bytecode_lines(code: types.CodeType) -> set[int]:
    """Extract all line numbers that emit executable bytecode across all code objects."""
    lines: set[int] = set()
    for co in _iter_code_objects(code):
        # Collect lines from co_lines() that actually contain non-trivial instructions.
        instrs = list(dis.get_instructions(co))
        # Group instructions by line number.
        line_ops: dict[int, list[str]] = defaultdict(list)
        current_line: int | None = None
        for ins in instrs:
            if ins.positions is not None and ins.positions.lineno is not None:
                current_line = ins.positions.lineno
            elif ins.starts_line is not None:
                current_line = ins.starts_line
            if current_line is not None and current_line > 0:
                line_ops[current_line].append(ins.opname)

        for lineno, ops in line_ops.items():
            # Skip synthetic RESUME/CACHE-only lines (e.g., module/function entry on line 0/def line)
            # unless there are real operations on that line. Note: keep NOP because CPython
            # emits NOP on `try:` and `pass` statements!
            if all(op in {"RESUME", "CACHE", "EXTENDED_ARG"} for op in ops):
                continue
            lines.add(lineno)
    return lines


def _build_multiline_map(source: str) -> tuple[dict[int, int], set[int]]:
    """Build physical-line -> canonical-statement-start-line map via stdlib tokenize.

    Also returns the set of all lines that are pure comments/whitespace.
    """
    line_map: dict[int, int] = {}
    code_lines: set[int] = set()

    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except tokenize.TokenError:
        return line_map, code_lines

    stmt_start: int | None = None
    paren_depth = 0
    for tok in tokens:
        ttype = tok.type
        if ttype in {
            tokenize.ENCODING,
            tokenize.NL,
            tokenize.COMMENT,
            tokenize.INDENT,
            tokenize.DEDENT,
            tokenize.ENDMARKER,
        }:
            continue
        if ttype == tokenize.NEWLINE:
            stmt_start = None
            paren_depth = 0
            continue

        start_line = tok.start[0]
        end_line = tok.end[0]
        for ln in range(start_line, end_line + 1):
            code_lines.add(ln)

        if stmt_start is None:
            stmt_start = start_line

        for ln in range(start_line, end_line + 1):
            line_map.setdefault(ln, stmt_start)

        if tok.string in {"(", "[", "{"}:
            paren_depth += 1
        elif tok.string in {")", "]", "}"}:
            paren_depth = max(0, paren_depth - 1)
        elif tok.string == ":" and paren_depth == 0:
            # End of compound statement header (e.g. `if x: y = 1` on same line or next line)
            stmt_start = None
        elif tok.string == ";" and paren_depth == 0:
            stmt_start = None

    return line_map, code_lines


def _node_span(node: ast.AST) -> tuple[int, int]:
    start = getattr(node, "lineno", 0)
    end = getattr(node, "end_lineno", start) or start
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        for dec in node.decorator_list:
            dec_line = getattr(dec, "lineno", start)
            if dec_line < start:
                start = dec_line
    return start, end


def _collect_docstring_lines(tree: ast.AST) -> set[int]:
    """Identify docstring statement lines (module/class/function first bare string literal)."""
    doc_lines: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            s, e = _node_span(node.body[0])
            doc_lines.update(range(s, e + 1))
    return doc_lines


def _collect_ast_statement_lines(tree: ast.AST) -> set[int]:
    """Collect canonical executable statement start lines directly from the AST."""
    stmts: set[int] = set()

    def visit_body(body: list[ast.stmt], *, is_scope_root: bool = False) -> None:
        for idx, stmt in enumerate(body):
            # Only the first bare string literal of a module/class/function is a docstring.
            if (
                is_scope_root
                and idx == 0
                and isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            ):
                continue
            visit_stmt(stmt)

    def visit_stmt(stmt: ast.stmt) -> None:
        if isinstance(stmt, (ast.Global, ast.Nonlocal)):
            return
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for dec in stmt.decorator_list:
                stmts.add(dec.lineno)
            stmts.add(stmt.lineno)
            visit_body(stmt.body, is_scope_root=True)
        elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
            stmts.add(stmt.lineno)
            visit_body(stmt.body)
            visit_body(stmt.orelse)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            stmts.add(stmt.lineno)
            visit_body(stmt.body)
        elif isinstance(stmt, (ast.Try, ast.TryStar)):
            stmts.add(stmt.lineno)
            visit_body(stmt.body)
            for handler in stmt.handlers:
                stmts.add(handler.lineno)
                visit_body(handler.body)
            visit_body(stmt.orelse)
            visit_body(stmt.finalbody)
        elif isinstance(stmt, ast.Match):
            stmts.add(stmt.lineno)
            for case in stmt.cases:
                pat_ln = getattr(case.pattern, "lineno", None)
                if isinstance(pat_ln, int):
                    stmts.add(pat_ln)
                visit_body(case.body)
        else:
            # Simple statement (Assign, AnnAssign, AugAssign, Return, Raise, Pass, Import, etc.)
            # Note: In Python 3.12+, bare `x: int` at function scope emits no runtime bytecode!
            stmts.add(stmt.lineno)

    if isinstance(tree, ast.Module):
        visit_body(tree.body, is_scope_root=True)

    return stmts


def _collect_local_bare_annassign_lines(tree: ast.AST) -> set[int]:
    """Identify bare `x: T` (no value) inside functions, which emit no bytecode in Python."""
    bare: set[int] = set()

    def walk_scope(body: list[ast.stmt], in_function: bool) -> None:
        for stmt in body:
            if (
                isinstance(stmt, ast.AnnAssign)
                and stmt.value is None
                and isinstance(stmt.target, ast.Name)
                and in_function
            ):
                bare.add(stmt.lineno)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                walk_scope(stmt.body, True)
            elif isinstance(stmt, ast.ClassDef):
                walk_scope(stmt.body, False)
            elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                walk_scope(stmt.body, in_function)
                walk_scope(stmt.orelse, in_function)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                walk_scope(stmt.body, in_function)
            elif isinstance(stmt, (ast.Try, ast.TryStar)):
                walk_scope(stmt.body, in_function)
                for h in stmt.handlers:
                    walk_scope(h.body, in_function)
                walk_scope(stmt.orelse, in_function)
                walk_scope(stmt.finalbody, in_function)
            elif isinstance(stmt, ast.Match):
                for c in stmt.cases:
                    walk_scope(c.body, in_function)

    if isinstance(tree, ast.Module):
        walk_scope(tree.body, False)
    return bare


def _compute_excluded_lines(
    source_lines: list[str],
    tree: ast.AST,
    line_map: dict[int, int],
    exclude_regexes: tuple[re.Pattern[str], ...],
) -> set[int]:
    """Compute all excluded physical lines using coverage.py AST block expansion."""
    if not exclude_regexes:
        return set()

    matched_lines: set[int] = set()
    for idx, line in enumerate(source_lines, start=1):
        if _matches_any(line, exclude_regexes):
            matched_lines.add(idx)

    if not matched_lines:
        return set()

    excluded: set[int] = set(matched_lines)

    # Expand multiline simple statements when any physical line of the statement matched.
    stmt_to_phys: dict[int, set[int]] = defaultdict(set)
    for phys, canon in line_map.items():
        stmt_to_phys[canon].add(phys)
    for ln in list(matched_lines):
        canon = line_map.get(ln, ln)
        excluded.update(stmt_to_phys.get(canon, {ln}))

    def _body_span(stmts: list[ast.stmt]) -> tuple[int, int] | None:
        if not stmts:
            return None
        s = min(_node_span(st)[0] for st in stmts)
        e = max(_node_span(st)[1] for st in stmts)
        return s, e

    def _header_lines(start: int, body_start: int) -> set[int]:
        if body_start <= start:
            return {start}
        return set(range(start, body_start))

    def _find_keyword_line(search_start: int, search_end: int, keyword: str) -> int | None:
        pat = re.compile(rf"^\s*{keyword}\b")
        for ln in range(max(1, search_start), min(len(source_lines), search_end) + 1):
            if pat.match(source_lines[ln - 1]):
                return ln
        return None

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            span_start, span_end = _node_span(node)
            body_first = _node_span(node.body[0])[0] if node.body else span_end
            header = _header_lines(span_start, body_first)
            is_excluded_ellipsis_stub = (
                len(node.body) == 1
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and node.body[0].value.value is Ellipsis
                and node.body[0].lineno in matched_lines
            )
            if (header & matched_lines) or is_excluded_ellipsis_stub:
                excluded.update(range(span_start, span_end + 1))

        elif isinstance(node, ast.If):
            body_span = _body_span(node.body)
            if body_span:
                header = _header_lines(node.lineno, body_span[0])
                if header & matched_lines:
                    excluded.update(range(node.lineno, body_span[1] + 1))
            if node.orelse and not (len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If)):
                # Check for explicit `else:` (not `elif` which is a nested ast.If)
                orelse_span = _body_span(node.orelse)
                if orelse_span and body_span:
                    else_line = _find_keyword_line(body_span[1], orelse_span[0], "else")
                    if else_line is not None and else_line in matched_lines:
                        excluded.update(range(else_line, orelse_span[1] + 1))

        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            body_span = _body_span(node.body)
            if body_span:
                header = _header_lines(node.lineno, body_span[0])
                if header & matched_lines:
                    _, full_end = _node_span(node)
                    excluded.update(range(node.lineno, full_end + 1))
            if node.orelse and body_span:
                orelse_span = _body_span(node.orelse)
                if orelse_span:
                    else_line = _find_keyword_line(body_span[1], orelse_span[0], "else")
                    if else_line is not None and else_line in matched_lines:
                        excluded.update(range(else_line, orelse_span[1] + 1))

        elif isinstance(node, (ast.With, ast.AsyncWith)):
            body_span = _body_span(node.body)
            if body_span:
                header = _header_lines(node.lineno, body_span[0])
                if header & matched_lines:
                    _, full_end = _node_span(node)
                    excluded.update(range(node.lineno, full_end + 1))

        elif isinstance(node, (ast.Try, ast.TryStar)):
            body_span = _body_span(node.body)
            if body_span and (_header_lines(node.lineno, body_span[0]) & matched_lines):
                _, full_end = _node_span(node)
                excluded.update(range(node.lineno, full_end + 1))
            for handler in node.handlers:
                h_start, h_end = _node_span(handler)
                h_body = _body_span(handler.body)
                h_header = _header_lines(h_start, h_body[0]) if h_body else {h_start}
                if h_header & matched_lines:
                    excluded.update(range(h_start, h_end + 1))
            if node.orelse:
                o_span = _body_span(node.orelse)
                prev_end = (
                    _node_span(node.handlers[-1])[1]
                    if node.handlers
                    else (body_span[1] if body_span else node.lineno)
                )
                if o_span:
                    else_line = _find_keyword_line(prev_end, o_span[0], "else")
                    if else_line is not None and else_line in matched_lines:
                        excluded.update(range(else_line, o_span[1] + 1))
            if node.finalbody:
                f_span = _body_span(node.finalbody)
                prev_end = node.lineno
                if node.orelse:
                    o_s = _body_span(node.orelse)
                    if o_s:
                        prev_end = o_s[1]
                elif node.handlers:
                    prev_end = _node_span(node.handlers[-1])[1]
                elif body_span:
                    prev_end = body_span[1]
                if f_span:
                    fin_line = _find_keyword_line(prev_end, f_span[0], "finally")
                    if fin_line is not None and fin_line in matched_lines:
                        excluded.update(range(fin_line, f_span[1] + 1))

        elif isinstance(node, ast.Match):
            s, e = _node_span(node)
            if node.lineno in matched_lines:
                excluded.update(range(s, e + 1))
            for case in node.cases:
                c_body = _body_span(case.body)
                c_start = getattr(case.pattern, "lineno", c_body[0] if c_body else s)
                if c_body and (_header_lines(c_start, c_body[0]) & matched_lines):
                    excluded.update(range(c_start, c_body[1] + 1))

    return excluded


def _is_constant_truthy(expr: ast.expr) -> bool | None:
    """Return True if expr is statically always truthy, False if always falsy, None otherwise."""
    if isinstance(expr, ast.Constant):
        return bool(expr.value)
    if isinstance(expr, ast.Name) and expr.id == "__debug__":
        return __debug__
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        inner = _is_constant_truthy(expr.operand)
        return None if inner is None else (not inner)
    return None


def _is_irrefutable_pattern(pattern: ast.pattern) -> bool:
    if isinstance(pattern, ast.MatchAs):
        return pattern.pattern is None
    if isinstance(pattern, ast.MatchOr):
        return any(_is_irrefutable_pattern(p) for p in pattern.patterns)
    return False


class _ArcBuilder:
    """Clean-room AST control-flow arc builder matching coverage.py arc semantics.

    Arcs are pairs ``(from_line, to_line)`` using canonical statement line numbers,
    with negative ``-scope_lineno`` indicating exit from a function/class/module.
    """

    def __init__(
        self,
        line_map: dict[int, int],
        statements: set[int],
        excluded: set[int],
    ) -> None:
        self.line_map = line_map
        self.statements = statements
        self.excluded = excluded
        self.arcs: set[tuple[int, int]] = set()
        self._loop_stack: list[tuple[int, set[int]]] = []  # (continue_target, break_exits)
        self._func_exit_stack: list[int] = []

    def _canon(self, lineno: int) -> int:
        if lineno < 0:
            return lineno
        return self.line_map.get(lineno, lineno)

    def _add_arc(self, start: int, end: int) -> None:
        if start == end:
            return
        if start > 0 and start in self.excluded:
            return
        if end > 0 and end in self.excluded:
            return
        self.arcs.add((start, end))

    def _connect(self, exits: set[int], target: int) -> None:
        for ex in exits:
            self._add_arc(ex, target)

    def _first_exec_line(self, node: ast.stmt) -> int:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.decorator_list:
                return self._canon(node.decorator_list[0].lineno)
            return self._canon(node.lineno)
        return self._canon(node.lineno)

    def build(self, tree: ast.Module) -> set[tuple[int, int]]:
        # In coverage.py, module exit is always `-1` (negative of module co_firstlineno).
        mod_exit = -1
        self._func_exit_stack.append(mod_exit)
        exits = self._visit_block(tree.body, set(), is_scope_root=True)
        self._connect(exits, mod_exit)
        self._func_exit_stack.pop()
        return self.arcs

    def _visit_block(
        self,
        body: list[ast.stmt],
        incoming: set[int],
        *,
        is_scope_root: bool = False,
    ) -> set[int]:
        exits = set(incoming)
        for idx, stmt in enumerate(body):
            # Skip only actual docstrings (first bare string in scope root)
            if (
                is_scope_root
                and idx == 0
                and isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            ):
                continue
            exits = self._visit_stmt(stmt, exits)
        return exits

    def _visit_comprehension_arcs(self, node: ast.AST) -> None:
        """Record comprehension generator branches (Python 3.12+ PEP 709 inlined)."""
        for child in ast.walk(node):
            if isinstance(child, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                comp_line = self._canon(child.lineno)
                for gen in child.generators:
                    gen_line = self._canon(gen.target.lineno)
                    if gen_line != comp_line:
                        self._add_arc(gen_line, comp_line)
                        self._add_arc(comp_line, gen_line)

    def _visit_stmt(self, stmt: ast.stmt, incoming: set[int]) -> set[int]:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            # Outer scope executes decorators then def/class line
            cur = set(incoming)
            for dec in stmt.decorator_list:
                dec_ln = self._canon(dec.lineno)
                if dec_ln in self.statements:
                    self._connect(cur, dec_ln)
                    cur = {dec_ln}
            def_ln = self._canon(stmt.lineno)
            if def_ln in self.statements:
                self._connect(cur, def_ln)
                cur = {def_ln}

            # Inner scope analyzed independently with its own exit `-co_firstlineno`
            # (for decorated functions/classes, CPython's co_firstlineno is the first decorator line).
            scope_exit = -self._first_exec_line(stmt)
            saved_loops = self._loop_stack
            self._loop_stack = []
            self._func_exit_stack.append(scope_exit)
            inner_exits = self._visit_block(stmt.body, set(), is_scope_root=True)
            self._connect(inner_exits, scope_exit)
            self._func_exit_stack.pop()
            self._loop_stack = saved_loops
            return cur

        if isinstance(stmt, ast.If):
            cond_ln = self._canon(stmt.lineno)
            self._connect(incoming, cond_ln)
            const_truth = _is_constant_truthy(stmt.test)

            out_exits: set[int] = set()
            if const_truth is not False:
                body_exits = self._visit_block(stmt.body, {cond_ln})
                out_exits.update(body_exits)

            if const_truth is not True:
                if stmt.orelse:
                    else_exits = self._visit_block(stmt.orelse, {cond_ln})
                    out_exits.update(else_exits)
                else:
                    out_exits.add(cond_ln)
            return out_exits

        if isinstance(stmt, (ast.For, ast.AsyncFor)):
            loop_ln = self._canon(stmt.lineno)
            self._connect(incoming, loop_ln)
            break_exits: set[int] = set()
            self._loop_stack.append((loop_ln, break_exits))
            body_exits = self._visit_block(stmt.body, {loop_ln})
            self._connect(body_exits, loop_ln)
            self._loop_stack.pop()

            out_exits = set(break_exits)
            if stmt.orelse:
                else_exits = self._visit_block(stmt.orelse, {loop_ln})
                out_exits.update(else_exits)
            else:
                out_exits.add(loop_ln)
            return out_exits

        if isinstance(stmt, ast.While):
            loop_ln = self._canon(stmt.lineno)
            self._connect(incoming, loop_ln)
            const_truth = _is_constant_truthy(stmt.test)
            break_exits = set()
            self._loop_stack.append((loop_ln, break_exits))
            if const_truth is not False:
                body_exits = self._visit_block(stmt.body, {loop_ln})
                self._connect(body_exits, loop_ln)
            self._loop_stack.pop()

            out_exits = set(break_exits)
            if const_truth is not True:
                if stmt.orelse:
                    else_exits = self._visit_block(stmt.orelse, {loop_ln})
                    out_exits.update(else_exits)
                else:
                    out_exits.add(loop_ln)
            return out_exits

        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            with_ln = self._canon(stmt.lineno)
            self._connect(incoming, with_ln)
            return self._visit_block(stmt.body, {with_ln})

        if isinstance(stmt, (ast.Try, ast.TryStar)):
            try_ln = self._canon(stmt.lineno)
            self._connect(incoming, try_ln)
            body_exits = self._visit_block(stmt.body, {try_ln})

            handler_exits: set[int] = set()
            for handler in stmt.handlers:
                h_ln = self._canon(handler.lineno)
                # Exception can jump from any statement in try body to handler,
                # though coverage.py treats handler line as entry from try context.
                h_out = self._visit_block(handler.body, {h_ln})
                handler_exits.update(h_out)

            if stmt.orelse:
                else_exits = self._visit_block(stmt.orelse, body_exits)
                combined_exits = else_exits | handler_exits
            else:
                combined_exits = body_exits | handler_exits

            if stmt.finalbody:
                fin_exits = self._visit_block(stmt.finalbody, combined_exits)
                # When every path into `finally` already terminated (return/raise),
                # control resumes the pending return/raise rather than falling through.
                if not combined_exits:
                    return set()
                return fin_exits
            return combined_exits

        if isinstance(stmt, ast.Match):
            match_ln = self._canon(stmt.lineno)
            self._connect(incoming, match_ln)
            out_exits = set()
            prev_case_exits: set[int] = {match_ln}
            for case in stmt.cases:
                pat_ln = getattr(case.pattern, "lineno", None)
                case_ln = self._canon(pat_ln) if isinstance(pat_ln, int) else match_ln
                self._connect(prev_case_exits, case_ln)
                case_body_exits = self._visit_block(case.body, {case_ln})
                out_exits.update(case_body_exits)
                if _is_irrefutable_pattern(case.pattern) and case.guard is None:
                    prev_case_exits = set()
                else:
                    prev_case_exits = {case_ln}
            out_exits.update(prev_case_exits)
            return out_exits

        if isinstance(stmt, ast.Return):
            ln = self._canon(stmt.lineno)
            self._connect(incoming, ln)
            if self._func_exit_stack:
                self._add_arc(ln, self._func_exit_stack[-1])
            return set()

        if isinstance(stmt, ast.Raise):
            ln = self._canon(stmt.lineno)
            self._connect(incoming, ln)
            return set()

        if isinstance(stmt, ast.Break):
            ln = self._canon(stmt.lineno)
            self._connect(incoming, ln)
            if self._loop_stack:
                self._loop_stack[-1][1].add(ln)
            return set()

        if isinstance(stmt, ast.Continue):
            ln = self._canon(stmt.lineno)
            self._connect(incoming, ln)
            if self._loop_stack:
                self._add_arc(ln, self._loop_stack[-1][0])
            return set()

        # Simple statement
        ln = self._canon(stmt.lineno)
        if ln in self.statements:
            self._connect(incoming, ln)
            return {ln}
        return incoming


def _classify_non_executable_ast(
    tree: ast.Module,
    *,
    is_init_file: bool,
    is_pyi: bool,
) -> tuple[bool, str]:
    """Determine if a Python module is non-executable (empty, stub, pure re-export __init__)."""
    if is_pyi:
        return True, "type_stub_pyi"

    meaningful_stmts: list[ast.stmt] = []
    for stmt in tree.body:
        # Ignore module docstring / bare string literals
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ):
            continue
        # Ignore `from __future__ import ...`
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__":
            continue
        # Ignore `if TYPE_CHECKING:` blocks
        if isinstance(stmt, ast.If) and _is_type_checking_guard(stmt.test):
            continue
        meaningful_stmts.append(stmt)

    if not meaningful_stmts:
        return True, "empty_or_docstring_only"

    if is_init_file:
        # Pure re-export / metadata __init__.py: only imports, `__all__`, `__version__`, etc.
        all_reexport = True
        for stmt in meaningful_stmts:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(stmt, ast.Assign) and all(
                isinstance(t, ast.Name)
                and t.id in {"__all__", "__version__", "__author__", "__title__", "__license__"}
                for t in stmt.targets
            ):
                continue
            if (
                isinstance(stmt, ast.AnnAssign)
                and isinstance(stmt.target, ast.Name)
                and stmt.target.id in {"__all__", "__version__"}
            ):
                continue
            all_reexport = False
            break
        if all_reexport:
            return True, "pure_reexport_init"

    return False, ""


def _is_type_checking_guard(expr: ast.expr) -> bool:
    return (isinstance(expr, ast.Name) and expr.id == "TYPE_CHECKING") or (
        isinstance(expr, ast.Attribute) and expr.attr == "TYPE_CHECKING"
    )


def analyze_python_statements(
    source: str,
    *,
    filename: str = "<string>",
    exclude_lines: tuple[str, ...] = DEFAULT_EXCLUDE_LINES,
    partial_branches: tuple[str, ...] = DEFAULT_PARTIAL_BRANCHES,
    partial_always: tuple[str, ...] = DEFAULT_PARTIAL_ALWAYS,
    is_init_file: bool = False,
    is_pyi: bool = False,
) -> SourceAnalysis:
    """Analyze Python source code for executable statements, exclusions, and branch arcs.

    Combines CPython's stdlib ``compile()`` bytecode line tables with ``ast`` and
    ``tokenize`` to mirror ``coverage.py`` v7.x accounting accurately.
    """
    source_lines = source.splitlines()
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError:
        return SourceAnalysis(
            statements=frozenset(),
            excluded=frozenset(),
            line_map={},
            arcs=frozenset(),
            branch_lines=frozenset(),
            exit_counts={},
            partial_excluded_lines=frozenset(),
            is_non_executable=True,
            non_executable_reason="syntax_error",
        )

    is_non_exec, non_exec_reason = _classify_non_executable_ast(
        tree,
        is_init_file=is_init_file or filename.endswith("__init__.py"),
        is_pyi=is_pyi or filename.endswith(".pyi"),
    )

    line_map, _ = _build_multiline_map(source)
    doc_lines = _collect_docstring_lines(tree)
    ast_stmts = _collect_ast_statement_lines(tree)
    local_bare_ann = _collect_local_bare_annassign_lines(tree)

    # Compile to CPython bytecode to confirm which lines actually produce executable code.
    bytecode_lines: set[int] = set()
    try:
        compiled = compile(source, filename, "exec", dont_inherit=True)
        bytecode_lines = _raw_bytecode_lines(compiled)
    except (SyntaxError, ValueError, TypeError):
        bytecode_lines = set(ast_stmts)

    # Map every bytecode line to its canonical statement start line.
    mapped_bytecode = {line_map.get(ln, ln) for ln in bytecode_lines if ln not in doc_lines}
    # Intersect AST statements with actual CPython bytecode lines so version-specific
    # non-emitting statements (e.g., PEP 649 deferred class annotations in Python 3.14,
    # bare local annotations, global/nonlocal) match CPython & coverage.py identically.
    canon_ast = {line_map.get(ln, ln) for ln in (ast_stmts - local_bare_ann - doc_lines)}
    canon_statements = canon_ast & mapped_bytecode if mapped_bytecode else canon_ast

    exclude_regexes = _compile_regex_list(exclude_lines)
    raw_excluded = _compute_excluded_lines(source_lines, tree, line_map, exclude_regexes)
    excluded_stmts = canon_statements & raw_excluded
    active_statements = canon_statements - excluded_stmts

    # Partial branch exclusions (`# pragma: no branch`, `while True:`, etc.)
    partial_regexes = _compile_regex_list((*partial_branches, *partial_always))
    partial_excluded: set[int] = set()
    if partial_regexes:
        for idx, line in enumerate(source_lines, start=1):
            if _matches_any(line, partial_regexes):
                partial_excluded.add(line_map.get(idx, idx))

    # Build branch arc graph.
    arc_builder = _ArcBuilder(line_map, active_statements, raw_excluded)
    arcs = arc_builder.build(tree)

    # Count outgoing exits per line (excluding partial-branch excluded lines).
    exits_by_from: dict[int, set[int]] = defaultdict(set)
    for start, end in arcs:
        exits_by_from[start].add(end)

    exit_counts: dict[int, int] = {}
    branch_lines: set[int] = set()
    for from_ln, targets in exits_by_from.items():
        if from_ln in partial_excluded:
            continue
        if len(targets) > 1:
            exit_counts[from_ln] = len(targets)
            branch_lines.add(from_ln)

    with_lines = frozenset(
        line_map.get(node.lineno, node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, (ast.With, ast.AsyncWith))
    )

    return SourceAnalysis(
        statements=frozenset(active_statements),
        excluded=frozenset(excluded_stmts),
        line_map=line_map,
        arcs=frozenset(arcs),
        branch_lines=frozenset(branch_lines),
        exit_counts=exit_counts,
        partial_excluded_lines=frozenset(partial_excluded),
        is_non_executable=is_non_exec,
        non_executable_reason=non_exec_reason,
        with_lines=with_lines,
    )
