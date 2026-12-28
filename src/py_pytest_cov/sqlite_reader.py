"""Zero-dependency stdlib sqlite3 reader and shard combiner for coverage.py .coverage DBs."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .ast_analyzer import analyze_python_statements
from .config import (
    file_matches_config_filters,
    load_coverage_config,
    remap_path_with_config,
)
from .models import (
    AnalysisDiagnostics,
    CoverageConfig,
    CoverageReport,
    FileCoverage,
    compute_percent,
    summarize_files,
)


def numbits_to_nums(numbits: bytes) -> set[int]:
    """Decode coverage.py ``numbits`` binary bitmap into a set of line numbers.

    Identical to ``coverage.numbits.numbits_to_nums``: bit ``j`` of byte ``i``
    represents line number ``8 * i + j``.
    """
    nums: set[int] = set()
    for byte_idx, byte_val in enumerate(numbits):
        if byte_val == 0:
            continue
        base = byte_idx << 3
        for bit in range(8):
            if byte_val & (1 << bit):
                nums.add(base + bit)
    return nums


def nums_to_numbits(nums: Sequence[int] | set[int]) -> bytes:
    """Encode line numbers into coverage.py ``numbits`` binary bitmap."""
    positive = [n for n in nums if n >= 0]
    if not positive:
        return b""
    max_num = max(positive)
    buf = bytearray((max_num >> 3) + 1)
    for n in positive:
        buf[n >> 3] |= 1 << (n & 7)
    return bytes(buf)


@dataclass
class _RawFileData:
    raw_paths: set[str]
    lines: set[int]
    arcs: set[tuple[int, int]]
    contexts: set[str]


def _read_single_sqlite_db(db_path: Path) -> tuple[dict[str, str], dict[str, _RawFileData]]:
    """Read raw meta, files, line_bits, arcs, and contexts from a .coverage SQLite DB."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Coverage SQLite database not found: {db_path}")

    resolved_db = db_path.resolve()
    # Reject symlinked SQLite sidecar files before opening.
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{resolved_db}{suffix}")
        if sidecar.is_symlink():
            raise ValueError(f"Refusing to open coverage SQLite DB with symlinked sidecar: {sidecar}")

    # Use RFC 8089 percent-encoded file:// URI (handles `?`, `#`, `%`, spaces, Windows drives)
    # with read-only immutable mode so SQLite neither writes nor reads external sidecars.
    uri = f"{resolved_db.as_uri()}?mode=ro&immutable=1"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise ValueError(f"Invalid or unreadable coverage.py SQLite database '{db_path}': {exc}") from exc

    try:
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "file" not in tables:
                raise ValueError(
                    f"Not a valid coverage.py SQLite database (missing 'file' table): {db_path}"
                )

            meta: dict[str, str] = {}
            if "meta" in tables:
                for k, v in conn.execute("SELECT key, value FROM meta").fetchall():
                    meta[str(k)] = str(v)

            file_id_to_path: dict[int, str] = {}
            raw_by_path: dict[str, _RawFileData] = {}
            for fid, fpath in conn.execute("SELECT id, path FROM file").fetchall():
                path_str = str(fpath)
                file_id_to_path[int(fid)] = path_str
                raw_by_path[path_str] = _RawFileData(
                    raw_paths={path_str},
                    lines=set(),
                    arcs=set(),
                    contexts=set(),
                )

            context_id_to_name: dict[int, str] = {}
            if "context" in tables:
                for cid, cname in conn.execute("SELECT id, context FROM context").fetchall():
                    context_id_to_name[int(cid)] = str(cname)

            if "line_bits" in tables:
                for fid, cid, blob in conn.execute(
                    "SELECT file_id, context_id, numbits FROM line_bits"
                ).fetchall():
                    lb_path = file_id_to_path.get(int(fid))
                    if lb_path is None:
                        continue
                    entry = raw_by_path[lb_path]
                    if isinstance(blob, (bytes, bytearray, memoryview)):
                        entry.lines.update(numbits_to_nums(bytes(blob)))
                    ctx = context_id_to_name.get(int(cid), "")
                    if ctx:
                        entry.contexts.add(ctx)

            if "arc" in tables:
                for fid, cid, fromno, tono in conn.execute(
                    "SELECT file_id, context_id, fromno, tono FROM arc"
                ).fetchall():
                    arc_path = file_id_to_path.get(int(fid))
                    if arc_path is None:
                        continue
                    entry = raw_by_path[arc_path]
                    f_ln = int(fromno)
                    t_ln = int(tono)
                    entry.arcs.add((f_ln, t_ln))
                    if f_ln > 0:
                        entry.lines.add(f_ln)
                    if t_ln > 0:
                        entry.lines.add(t_ln)
                    ctx = context_id_to_name.get(int(cid), "")
                    if ctx:
                        entry.contexts.add(ctx)
        except sqlite3.Error as exc:
            raise ValueError(
                f"Corrupt or unreadable coverage.py SQLite database '{db_path}': {exc}"
            ) from exc
    finally:
        conn.close()

    return meta, raw_by_path


def _contained_file(candidate: Path, root_resolved: Path) -> Path | None:
    """Return resolved file path iff it exists and stays strictly within root_resolved."""
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_file() or not resolved.is_relative_to(root_resolved):
        return None
    return resolved


def _resolve_source_path(
    remapped_rel: str,
    raw_paths: set[str],
    repo_root: Path | None,
) -> Path | None:
    """Locate the Python source file on disk for statement/branch analysis.

    When ``repo_root`` is provided, strictly enforces containment within ``repo_root``
    (rejecting CWD fallbacks, raw external paths, and symlinks escaping ``repo_root``).
    """
    if repo_root is not None:
        root_resolved = repo_root.resolve()
        remapped_p = Path(remapped_rel)
        if not remapped_p.is_absolute() and not remapped_rel.startswith("/"):
            found = _contained_file(root_resolved / remapped_p, root_resolved)
            if found is not None:
                return found
        else:
            found = _contained_file(remapped_p, root_resolved)
            if found is not None:
                return found
        for raw in sorted(raw_paths):
            raw_p = Path(raw)
            if raw_p.is_absolute():
                found = _contained_file(raw_p, root_resolved)
                if found is not None:
                    return found
        return None

    remapped_p = Path(remapped_rel)
    if remapped_p.is_file():
        return remapped_p
    for raw in sorted(raw_paths):
        p = Path(raw)
        if p.is_file():
            return p
    return None


def _build_file_coverage_from_sqlite(
    rel_path: str,
    raw_data: _RawFileData,
    *,
    has_arcs: bool,
    config: CoverageConfig,
    repo_root: Path | None,
    warnings: list[str],
) -> FileCoverage | None:
    """Compute exact statement and branch coverage for one file from SQLite measurements."""
    src_path = _resolve_source_path(rel_path, raw_data.raw_paths, repo_root)
    if src_path is None:
        warnings.append(f"No source file found for measured path '{rel_path}'")
        if config.ignore_errors:
            return None
        # Even without ignore_errors, avoid crashing when reading stale DBs; record measured lines.
        executed = tuple(sorted(ln for ln in raw_data.lines if ln > 0))
        return FileCoverage(
            path=rel_path,
            role="production",
            status="measured",
            statements_total=len(executed),
            statements_covered=len(executed),
            executed_lines=executed,
            missing_lines=(),
            excluded_lines=(),
            has_arcs=has_arcs,
            coverage_pct=100.0,
            statement_coverage_pct=100.0,
            branch_coverage_pct=100.0 if has_arcs else None,
            classification_reason="source_missing_fallback",
            contexts=tuple(sorted(raw_data.contexts)),
        )

    try:
        source_text = src_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        warnings.append(f"Could not read source file '{src_path}': {exc}")
        return None

    analysis = analyze_python_statements(
        source_text,
        filename=str(src_path),
        exclude_lines=config.exclude_lines,
        partial_branches=config.partial_branches,
        partial_always=config.partial_always,
        is_init_file=src_path.name == "__init__.py",
        is_pyi=src_path.suffix == ".pyi",
    )

    # Map raw executed lines through multiline statement map and intersect with active statements.
    mapped_exec_lines = {analysis.map_line(ln) for ln in raw_data.lines if ln > 0}
    executed_stmts = sorted(analysis.statements & mapped_exec_lines)
    missing_stmts = sorted(analysis.statements - mapped_exec_lines)
    excluded_stmts = sorted(analysis.excluded)

    num_statements = len(analysis.statements)
    covered_lines = len(executed_stmts)

    # Branch arc computation when `has_arcs` is True.
    num_branches = 0
    covered_branches = 0
    partial_branches = 0
    executed_branches: list[tuple[int, int]] = []
    missing_branches: list[tuple[int, int]] = []

    if has_arcs:
        mapped_exec_arcs: set[tuple[int, int]] = set()
        for f_ln, t_ln in raw_data.arcs:
            mf = analysis.map_line(f_ln)
            mt = analysis.map_line(t_ln)
            if mf != mt:
                mapped_exec_arcs.add((mf, mt))

        # CPython executes `with.__exit__` on the `with` header line when leaving a
        # `with` block (recording `(body_line, with_line)` and `(with_line, next_line)`).
        # Collapse those hops so `(body_line, next_line)` is recognized as taken.
        if analysis.with_lines:
            with_outgoing: dict[int, set[int]] = defaultdict(set)
            for mf, mt in mapped_exec_arcs:
                if mf in analysis.with_lines:
                    with_outgoing[mf].add(mt)
            extra_arcs: set[tuple[int, int]] = set()
            for mf, mt in mapped_exec_arcs:
                if mt in analysis.with_lines and mf > mt and mt in with_outgoing:
                    for nxt in with_outgoing[mt]:
                        if nxt != mf:
                            extra_arcs.add((mf, nxt))
            mapped_exec_arcs.update(extra_arcs)

        # Group possible arcs by branch origin line.
        possible_by_from: dict[int, set[int]] = defaultdict(set)
        for s_ln, e_ln in analysis.arcs:
            if s_ln in analysis.branch_lines:
                possible_by_from[s_ln].add(e_ln)

        executed_set = set(executed_stmts)
        for from_ln in sorted(possible_by_from):
            possible_targets = possible_by_from[from_ln]
            if len(possible_targets) < 2:
                continue
            taken_targets = {t for t in possible_targets if (from_ln, t) in mapped_exec_arcs}

            missing_targets = possible_targets - taken_targets
            num_branches += len(possible_targets)
            covered_branches += len(taken_targets)
            if from_ln in executed_set and missing_targets:
                partial_branches += len(missing_targets)
            for t in sorted(taken_targets):
                executed_branches.append((from_ln, t))
            for t in sorted(missing_targets):
                missing_branches.append((from_ln, t))

    combined_pct, stmt_pct, branch_pct = compute_percent(
        covered_lines,
        num_statements,
        covered_branches,
        num_branches,
        has_arcs=has_arcs,
    )

    return FileCoverage(
        path=rel_path,
        role="production",
        status="measured",
        statements_total=num_statements,
        statements_covered=covered_lines,
        missing_lines=tuple(missing_stmts),
        executed_lines=tuple(executed_stmts),
        excluded_lines=tuple(excluded_stmts),
        branches_total=num_branches,
        branches_covered=covered_branches,
        partial_branches=partial_branches,
        executed_branches=tuple(executed_branches),
        missing_branches=tuple(missing_branches),
        has_arcs=has_arcs,
        coverage_pct=combined_pct,
        statement_coverage_pct=stmt_pct,
        branch_coverage_pct=branch_pct,
        classification_reason="measured_sqlite",
        contexts=tuple(sorted(raw_data.contexts)),
    )


def combine_coverage_sqlite(
    paths: Sequence[Path | str],
    *,
    config: CoverageConfig | None = None,
    repo_root: Path | None = None,
    apply_filters: bool = True,
) -> CoverageReport:
    """Read and combine one or more coverage.py SQLite ``.coverage`` / ``.coverage.*`` files."""
    if not paths:
        raise ValueError("At least one .coverage SQLite path is required.")

    db_paths = [Path(p).resolve() for p in paths]
    inferred_root = repo_root.resolve() if repo_root is not None else db_paths[0].parent
    eff_config = (
        config
        if config is not None
        else (load_coverage_config(inferred_root) if apply_filters else CoverageConfig(config_root=inferred_root))
    )

    merged_raw: dict[str, _RawFileData] = {}
    has_arcs = False
    cov_version: str | None = None
    warnings: list[str] = []

    for db_path in db_paths:
        meta, raw_by_path = _read_single_sqlite_db(db_path)
        if meta.get("has_arcs") in {"1", "true", "True"}:
            has_arcs = True
        if meta.get("version") and cov_version is None:
            cov_version = meta["version"]

        for raw_path, data in raw_by_path.items():
            remapped = remap_path_with_config(raw_path, eff_config, inferred_root)
            existing = merged_raw.get(remapped)
            if existing is None:
                merged_raw[remapped] = _RawFileData(
                    raw_paths=set(data.raw_paths),
                    lines=set(data.lines),
                    arcs=set(data.arcs),
                    contexts=set(data.contexts),
                )
            else:
                existing.raw_paths.update(data.raw_paths)
                existing.lines.update(data.lines)
                existing.arcs.update(data.arcs)
                existing.contexts.update(data.contexts)

    file_records: list[FileCoverage] = []
    for rel_path in sorted(merged_raw):
        raw_data = merged_raw[rel_path]
        src_path = _resolve_source_path(rel_path, raw_data.raw_paths, inferred_root)
        if apply_filters and not file_matches_config_filters(
            rel_path,
            src_path,
            eff_config,
            repo_root=inferred_root,
            use_report_filters=True,
        ):
            continue
        rec = _build_file_coverage_from_sqlite(
            rel_path,
            raw_data,
            has_arcs=has_arcs,
            config=eff_config,
            repo_root=inferred_root,
            warnings=warnings,
        )
        if rec is not None:
            file_records.append(rec)

    files_tuple = tuple(file_records)
    summary = summarize_files(files_tuple, has_arcs=has_arcs)
    return CoverageReport(
        mode="runtime",
        files=files_tuple,
        summary=summary,
        repo_root=inferred_root,
        artifacts=tuple(str(p) for p in db_paths),
        config=eff_config,
        format_source="sqlite",
        coverage_version=cov_version,
        diagnostics=AnalysisDiagnostics(warnings=tuple(warnings)),
    )


def parse_coverage_sqlite(
    path: Path | str,
    *,
    config: CoverageConfig | None = None,
    repo_root: Path | None = None,
    apply_filters: bool = True,
) -> CoverageReport:
    """Parse a single coverage.py SQLite ``.coverage`` database."""
    return combine_coverage_sqlite(
        [path],
        config=config,
        repo_root=repo_root,
        apply_filters=apply_filters,
    )
