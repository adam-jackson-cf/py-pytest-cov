"""Parsers and mergers for coverage.json, Cobertura coverage.xml, and lcov.info."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .config import remap_path_with_config
from .models import (
    AnalysisDiagnostics,
    CoverageConfig,
    CoverageReport,
    FileCoverage,
    compute_percent,
    summarize_files,
)

_COND_COV_RE = re.compile(r"\((\d+)/(\d+)\)")
_UNSAFE_XML_BYTES_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_UNSAFE_XML_TEXT_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class UnsafeXmlError(ValueError):
    """Raised when an XML coverage artifact contains unsafe DOCTYPE or ENTITY declarations."""


def _clean_positive_lines(raw: Any) -> tuple[int, ...]:
    """Filter JSON line lists to strictly positive integers, rejecting booleans and <= 0."""
    if not isinstance(raw, list):
        return ()
    return tuple(sorted({x for x in raw if type(x) is int and x > 0}))


def _clean_branch_arcs(raw: Any) -> tuple[tuple[int, int], ...]:
    """Filter JSON branch arc pairs, rejecting booleans, non-positive origins, and 0 targets."""
    if not isinstance(raw, list):
        return ()
    cleaned: set[tuple[int, int]] = set()
    for pair in raw:
        if (
            isinstance(pair, list)
            and len(pair) == 2
            and type(pair[0]) is int
            and type(pair[1]) is int
            and pair[0] > 0
            and pair[1] != 0
        ):
            cleaned.add((pair[0], pair[1]))
    return tuple(sorted(cleaned))


def _safe_nonneg_int(val: Any, default: int) -> int:
    """Return val if it is a non-negative int (excluding bool), otherwise default."""
    return val if (type(val) is int and val >= 0) else default


def _is_contained_file(candidate: Path, root: Path) -> bool:
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return False
    return resolved.is_file() and resolved.is_relative_to(root)


def _validate_safe_xml_bytes(raw: bytes, source: Path) -> None:
    """Reject XML inputs containing DOCTYPE or ENTITY declarations before parsing."""
    if _UNSAFE_XML_BYTES_RE.search(raw):
        raise UnsafeXmlError(
            f"Unsafe XML declaration (DOCTYPE/ENTITY) rejected in {source}"
        )
    # Also decode UTF-16/UTF-8 text so multi-byte encoded declarations cannot bypass byte scanning.
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        decoded = raw.decode("utf-16", errors="replace")
    else:
        decoded = raw.decode("utf-8", errors="replace")
    if _UNSAFE_XML_TEXT_RE.search(decoded):
        raise UnsafeXmlError(
            f"Unsafe XML declaration (DOCTYPE/ENTITY) rejected in {source}"
        )


def parse_coverage_json(
    path: Path | str,
    *,
    repo_root: Path | None = None,
    config: CoverageConfig | None = None,
) -> CoverageReport:
    """Parse ``coverage json`` or ``coverage-summary.json`` into a CoverageReport."""
    p = Path(path).resolve()
    raw_data: Any = json.loads(p.read_text(encoding="utf-8-sig"))
    if not isinstance(raw_data, dict):
        raise ValueError(
            f"Expected JSON object at root of coverage file '{p}', got {type(raw_data).__name__}"
        )
    data: dict[str, Any] = raw_data
    root = repo_root.resolve() if repo_root is not None else p.parent

    # Handle coverage.py JSON format (`{"meta": ..., "files": {...}, "totals": {...}}`)
    if "files" in data and isinstance(data["files"], dict):
        meta_raw = data.get("meta")
        meta: dict[str, Any] = meta_raw if isinstance(meta_raw, dict) else {}
        has_arcs = bool(meta.get("branch_coverage", False))
        cov_version = str(meta["version"]) if meta.get("version") is not None else None
        records: list[FileCoverage] = []

        for raw_file, fdata in sorted(data["files"].items()):
            if not isinstance(fdata, dict):
                continue
            rel = remap_path_with_config(str(raw_file), config, root)
            summary_raw = fdata.get("summary")
            summary: dict[str, Any] = summary_raw if isinstance(summary_raw, dict) else {}

            executed_lines = _clean_positive_lines(fdata.get("executed_lines"))
            missing_lines = _clean_positive_lines(fdata.get("missing_lines"))
            excluded_lines = _clean_positive_lines(fdata.get("excluded_lines"))

            stmts_total = _safe_nonneg_int(
                summary.get("num_statements"), len(executed_lines) + len(missing_lines)
            )
            stmts_cov = _safe_nonneg_int(
                summary.get("covered_lines"), len(executed_lines)
            )

            exec_branches = _clean_branch_arcs(fdata.get("executed_branches"))
            miss_branches = _clean_branch_arcs(fdata.get("missing_branches"))
            branches_total = _safe_nonneg_int(
                summary.get("num_branches"), len(exec_branches) + len(miss_branches)
            )
            branches_cov = _safe_nonneg_int(
                summary.get("covered_branches"), len(exec_branches)
            )
            partial_branches = _safe_nonneg_int(summary.get("num_partial_branches"), 0)
            file_has_arcs = has_arcs or "num_branches" in summary or bool(exec_branches or miss_branches)

            combined_pct, stmt_pct, branch_pct = compute_percent(
                stmts_cov,
                stmts_total,
                branches_cov,
                branches_total,
                has_arcs=file_has_arcs,
            )

            records.append(
                FileCoverage(
                    path=rel,
                    role="production",
                    status="measured",
                    statements_total=stmts_total,
                    statements_covered=stmts_cov,
                    missing_lines=missing_lines,
                    executed_lines=executed_lines,
                    excluded_lines=excluded_lines,
                    branches_total=branches_total,
                    branches_covered=branches_cov,
                    partial_branches=partial_branches,
                    executed_branches=exec_branches,
                    missing_branches=miss_branches,
                    has_arcs=file_has_arcs,
                    coverage_pct=combined_pct,
                    statement_coverage_pct=stmt_pct,
                    branch_coverage_pct=branch_pct,
                    classification_reason="measured_json",
                )
            )

        files_tuple = tuple(records)
        return CoverageReport(
            mode="runtime",
            files=files_tuple,
            summary=summarize_files(files_tuple, has_arcs=has_arcs),
            repo_root=root,
            artifacts=(str(p),),
            config=config,
            format_source="json",
            coverage_version=cov_version,
        )

    # Handle coverage-summary.json style (`{"total": {...}, "path/to/file.py": {"lines": ...}}`)
    records = []
    any_branches = False
    for raw_key, fdata in sorted(data.items()):
        if raw_key == "total" or not isinstance(fdata, dict):
            continue
        lines_raw = fdata.get("lines")
        lines_obj: dict[str, Any] = lines_raw if isinstance(lines_raw, dict) else {}
        branches_raw = fdata.get("branches")
        branches_obj: dict[str, Any] = branches_raw if isinstance(branches_raw, dict) else {}
        stmts_total = _safe_nonneg_int(lines_obj.get("total"), 0)
        stmts_cov = _safe_nonneg_int(lines_obj.get("covered"), 0)
        br_total = _safe_nonneg_int(branches_obj.get("total"), 0)
        br_cov = _safe_nonneg_int(branches_obj.get("covered"), 0)
        file_arcs = bool(branches_obj) and br_total > 0
        if file_arcs:
            any_branches = True
        combined_pct, stmt_pct, branch_pct = compute_percent(
            stmts_cov, stmts_total, br_cov, br_total, has_arcs=file_arcs
        )
        records.append(
            FileCoverage(
                path=remap_path_with_config(str(raw_key), config, root),
                role="production",
                status="measured",
                statements_total=stmts_total,
                statements_covered=stmts_cov,
                branches_total=br_total,
                branches_covered=br_cov,
                has_arcs=file_arcs,
                coverage_pct=combined_pct,
                statement_coverage_pct=stmt_pct,
                branch_coverage_pct=branch_pct,
                classification_reason="measured_json_summary",
            )
        )

    files_tuple = tuple(records)
    return CoverageReport(
        mode="runtime",
        files=files_tuple,
        summary=summarize_files(files_tuple, has_arcs=any_branches),
        repo_root=root,
        artifacts=(str(p),),
        config=config,
        format_source="json_summary",
    )


def parse_cobertura_xml(
    path: Path | str,
    *,
    repo_root: Path | None = None,
    config: CoverageConfig | None = None,
) -> CoverageReport:
    """Parse Cobertura ``coverage.xml`` generated by coverage.py / pytest-cov."""
    p = Path(path).resolve()
    root = repo_root.resolve() if repo_root is not None else p.parent
    raw_xml = p.read_bytes()
    _validate_safe_xml_bytes(raw_xml, p)
    xml_root = ET.fromstring(raw_xml)

    sources = [
        (src.text or "").strip()
        for src in xml_root.findall("./sources/source")
        if (src.text or "").strip()
    ]

    # Accumulate per normalized filename (Cobertura can emit multiple <class> entries per file).
    file_hits: dict[str, dict[int, int]] = defaultdict(dict)
    file_branches: dict[str, dict[int, tuple[int, int]]] = defaultdict(dict)
    has_arcs = False

    for cls in xml_root.findall(".//class"):
        filename = cls.attrib.get("filename", "").strip()
        if not filename:
            continue

        # Try resolving against Cobertura <source> entries anchored to repo_root (not CWD).
        resolved_candidate = filename
        for src in sources:
            src_norm = src.replace("\\", "/")
            src_path = Path(src_norm)
            if src_path.is_absolute() or src_norm.startswith("/"):
                cand_str = f"{src_norm.rstrip('/')}/{filename.lstrip('/')}"
                remapped_cand = remap_path_with_config(cand_str, config, root)
                if _is_contained_file(root / remapped_cand, root):
                    resolved_candidate = remapped_cand
                    break
                if src_path.is_absolute() and _is_contained_file(src_path / filename, root):
                    resolved_candidate = str((src_path / filename).resolve())
                    break
            else:
                joined = root / src_path / filename
                if _is_contained_file(joined, root):
                    resolved_candidate = str(joined.resolve())
                    break
        rel = remap_path_with_config(resolved_candidate, config, root)

        for line_el in cls.findall("./lines/line"):
            try:
                lineno = int(line_el.attrib["number"])
                hits = int(line_el.attrib.get("hits", "0"))
            except (KeyError, ValueError):
                continue
            if lineno <= 0:
                continue
            prev_hits = file_hits[rel].get(lineno, 0)
            file_hits[rel][lineno] = max(prev_hits, hits)

            if line_el.attrib.get("branch", "").lower() == "true":
                has_arcs = True
                cond = line_el.attrib.get("condition-coverage", "")
                m = _COND_COV_RE.search(cond)
                if m:
                    cov_b = int(m.group(1))
                    tot_b = int(m.group(2))
                    prev_c, prev_t = file_branches[rel].get(lineno, (0, tot_b))
                    file_branches[rel][lineno] = (max(prev_c, cov_b), max(prev_t, tot_b))

    records: list[FileCoverage] = []
    for rel in sorted(file_hits):
        hits_map = file_hits[rel]
        exec_lines = tuple(sorted(ln for ln, h in hits_map.items() if h > 0))
        miss_lines = tuple(sorted(ln for ln, h in hits_map.items() if h == 0))
        stmts_total = len(hits_map)
        stmts_cov = len(exec_lines)

        br_map = file_branches.get(rel, {})
        br_total = sum(t for _, t in br_map.values())
        br_cov = sum(c for c, _ in br_map.values())
        partial = sum(1 for c, t in br_map.values() if 0 < c < t)

        combined_pct, stmt_pct, branch_pct = compute_percent(
            stmts_cov, stmts_total, br_cov, br_total, has_arcs=has_arcs
        )
        records.append(
            FileCoverage(
                path=rel,
                role="production",
                status="measured",
                statements_total=stmts_total,
                statements_covered=stmts_cov,
                missing_lines=miss_lines,
                executed_lines=exec_lines,
                branches_total=br_total,
                branches_covered=br_cov,
                partial_branches=partial,
                has_arcs=has_arcs,
                coverage_pct=combined_pct,
                statement_coverage_pct=stmt_pct,
                branch_coverage_pct=branch_pct,
                classification_reason="measured_cobertura_xml",
            )
        )

    files_tuple = tuple(records)
    return CoverageReport(
        mode="runtime",
        files=files_tuple,
        summary=summarize_files(files_tuple, has_arcs=has_arcs),
        repo_root=root,
        artifacts=(str(p),),
        config=config,
        format_source="cobertura_xml",
    )


def parse_lcov(
    path: Path | str,
    *,
    repo_root: Path | None = None,
    config: CoverageConfig | None = None,
) -> CoverageReport:
    """Parse LCOV ``lcov.info`` into a CoverageReport."""
    p = Path(path).resolve()
    root = repo_root.resolve() if repo_root is not None else p.parent
    text = p.read_text(encoding="utf-8", errors="replace")

    file_hits: dict[str, dict[int, int]] = defaultdict(dict)
    # key: (line, block, branch) -> hits
    file_brda: dict[str, dict[tuple[int, str, str], int]] = defaultdict(dict)
    has_arcs = False
    current_file: str | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("SF:"):
            sf = line[3:].strip()
            current_file = remap_path_with_config(sf, config, root)
            file_hits.setdefault(current_file, {})
        elif line == "end_of_record":
            current_file = None
        elif current_file is None:
            continue
        elif line.startswith("DA:"):
            parts = line[3:].split(",")
            if len(parts) >= 2:
                try:
                    ln = int(parts[0])
                    hits = int(parts[1])
                except ValueError:
                    continue
                file_hits[current_file][ln] = max(file_hits[current_file].get(ln, 0), hits)
        elif line.startswith("BRDA:"):
            parts = line[5:].split(",")
            if len(parts) >= 4:
                try:
                    ln = int(parts[0])
                except ValueError:
                    continue
                has_arcs = True
                key = (ln, parts[1], parts[2])
                taken = 0 if parts[3] in {"-", "0"} else int(parts[3])
                file_brda[current_file][key] = max(file_brda[current_file].get(key, 0), taken)

    records: list[FileCoverage] = []
    for rel in sorted(file_hits):
        hits_map = file_hits[rel]
        exec_lines = tuple(sorted(ln for ln, h in hits_map.items() if h > 0))
        miss_lines = tuple(sorted(ln for ln, h in hits_map.items() if h == 0))
        stmts_total = len(hits_map)
        stmts_cov = len(exec_lines)

        br_entries = file_brda.get(rel, {})
        br_total = len(br_entries)
        br_cov = sum(1 for h in br_entries.values() if h > 0)
        by_line: dict[int, list[int]] = defaultdict(list)
        for (ln, _, _), h in br_entries.items():
            by_line[ln].append(h)
        partial = sum(
            1
            for hs in by_line.values()
            if any(h > 0 for h in hs) and any(h == 0 for h in hs)
        )

        combined_pct, stmt_pct, branch_pct = compute_percent(
            stmts_cov, stmts_total, br_cov, br_total, has_arcs=has_arcs
        )
        records.append(
            FileCoverage(
                path=rel,
                role="production",
                status="measured",
                statements_total=stmts_total,
                statements_covered=stmts_cov,
                missing_lines=miss_lines,
                executed_lines=exec_lines,
                branches_total=br_total,
                branches_covered=br_cov,
                partial_branches=partial,
                has_arcs=has_arcs,
                coverage_pct=combined_pct,
                statement_coverage_pct=stmt_pct,
                branch_coverage_pct=branch_pct,
                classification_reason="measured_lcov",
            )
        )

    files_tuple = tuple(records)
    return CoverageReport(
        mode="runtime",
        files=files_tuple,
        summary=summarize_files(files_tuple, has_arcs=has_arcs),
        repo_root=root,
        artifacts=(str(p),),
        config=config,
        format_source="lcov",
    )


def merge_reports(reports: Sequence[CoverageReport]) -> CoverageReport:
    """Merge multiple CoverageReports by unioning executed lines and branches per file."""
    if not reports:
        return CoverageReport(
            mode="runtime",
            files=(),
            summary=summarize_files(()),
            format_source="merged",
        )
    if len(reports) == 1:
        return reports[0]

    by_path: dict[str, list[FileCoverage]] = defaultdict(list)
    artifacts: list[str] = []
    warnings: list[str] = []
    any_arcs = False
    repo_root: Path | None = None
    config: CoverageConfig | None = None

    for rep in reports:
        if repo_root is None and rep.repo_root is not None:
            repo_root = rep.repo_root
        if config is None and rep.config is not None:
            config = rep.config
        artifacts.extend(rep.artifacts)
        warnings.extend(rep.diagnostics.warnings)
        if rep.summary.has_arcs:
            any_arcs = True
        for f in rep.files:
            by_path[f.path].append(f)

    merged_files: list[FileCoverage] = []
    for path in sorted(by_path):
        items = by_path[path]
        if len(items) == 1:
            merged_files.append(items[0])
            continue

        measured_items = [x for x in items if x.status == "measured"]
        if not measured_items:
            merged_files.append(items[0])
            continue

        exec_lines: set[int] = set()
        all_lines: set[int] = set()
        excl_lines: set[int] = set()
        exec_branches: set[tuple[int, int]] = set()
        all_branches: set[tuple[int, int]] = set()
        contexts: set[str] = set()
        file_has_arcs = any(x.has_arcs for x in measured_items)

        for x in measured_items:
            exec_lines.update(x.executed_lines)
            all_lines.update(x.executed_lines)
            all_lines.update(x.missing_lines)
            excl_lines.update(x.excluded_lines)
            exec_branches.update(x.executed_branches)
            all_branches.update(x.executed_branches)
            all_branches.update(x.missing_branches)
            contexts.update(x.contexts)

        if all_lines:
            miss_lines = sorted(all_lines - exec_lines)
            stmts_total = len(all_lines)
            stmts_cov = len(exec_lines)
        else:
            # Summary-only records without line sets
            miss_lines = []
            stmts_total = max(x.statements_total for x in measured_items)
            stmts_cov = min(stmts_total, max(x.statements_covered for x in measured_items))

        if all_branches:
            miss_branches = sorted(all_branches - exec_branches)
            br_total = len(all_branches)
            br_cov = len(exec_branches)
            by_from: dict[int, set[int]] = defaultdict(set)
            for s, e in all_branches:
                by_from[s].add(e)
            partial = 0
            for s, targets in by_from.items():
                taken = {e for e in targets if (s, e) in exec_branches}
                if taken and len(taken) < len(targets):
                    partial += 1
        else:
            miss_branches = []
            br_total = max(x.branches_total for x in measured_items)
            br_cov = min(br_total, max(x.branches_covered for x in measured_items))
            partial = max(x.partial_branches for x in measured_items)

        combined_pct, stmt_pct, branch_pct = compute_percent(
            stmts_cov, stmts_total, br_cov, br_total, has_arcs=file_has_arcs
        )
        merged_files.append(
            FileCoverage(
                path=path,
                role=measured_items[0].role,
                status="measured",
                statements_total=stmts_total,
                statements_covered=stmts_cov,
                missing_lines=tuple(miss_lines),
                executed_lines=tuple(sorted(exec_lines)),
                excluded_lines=tuple(sorted(excl_lines)),
                branches_total=br_total,
                branches_covered=br_cov,
                partial_branches=partial,
                executed_branches=tuple(sorted(exec_branches)),
                missing_branches=tuple(miss_branches),
                has_arcs=file_has_arcs,
                coverage_pct=combined_pct,
                statement_coverage_pct=stmt_pct,
                branch_coverage_pct=branch_pct,
                classification_reason="merged_runtime",
                contexts=tuple(sorted(contexts)),
            )
        )

    files_tuple = tuple(merged_files)
    return CoverageReport(
        mode="runtime",
        files=files_tuple,
        summary=summarize_files(files_tuple, has_arcs=any_arcs),
        repo_root=repo_root,
        artifacts=tuple(dict.fromkeys(artifacts)),
        config=config,
        format_source="merged",
        diagnostics=AnalysisDiagnostics(warnings=tuple(dict.fromkeys(warnings))),
    )
