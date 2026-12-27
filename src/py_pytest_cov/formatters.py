"""Output formatters: coverage.py JSON, unified Enaible JSON, and text summary table."""

from __future__ import annotations

from typing import Any

from .models import (
    CoverageReport,
    FileCoverage,
    format_percent_display,
)


def _format_missing_ranges(lines: tuple[int, ...]) -> str:
    """Format sorted line numbers as compact ranges (e.g. '10-12, 18, 22-25')."""
    if not lines:
        return ""
    ranges: list[str] = []
    start = prev = lines[0]
    for ln in lines[1:]:
        if ln == prev + 1:
            prev = ln
        else:
            ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
            start = prev = ln
    ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
    return ", ".join(ranges)


def to_coverage_json(report: CoverageReport) -> dict[str, Any]:
    """Serialize CoverageReport to coverage.py ``coverage json`` compatible dict."""
    precision = report.config.precision if report.config is not None else 0
    has_arcs = report.summary.has_arcs

    files_dict: dict[str, dict[str, Any]] = {}
    for f in report.files:
        if f.status != "measured":
            continue
        pct = f.coverage_pct if f.coverage_pct is not None else 100.0
        stmt_pct = f.statement_coverage_pct if f.statement_coverage_pct is not None else 100.0
        file_summary: dict[str, Any] = {
            "covered_lines": f.statements_covered,
            "num_statements": f.statements_total,
            "percent_covered": pct,
            "percent_covered_display": format_percent_display(pct, precision),
            "missing_lines": len(f.missing_lines),
            "excluded_lines": len(f.excluded_lines),
            "percent_statements_covered": stmt_pct,
            "percent_statements_covered_display": format_percent_display(stmt_pct, precision),
        }
        entry: dict[str, Any] = {
            "executed_lines": list(f.executed_lines),
            "summary": file_summary,
            "missing_lines": list(f.missing_lines),
            "excluded_lines": list(f.excluded_lines),
        }
        if has_arcs or f.has_arcs:
            br_pct = f.branch_coverage_pct if f.branch_coverage_pct is not None else 100.0
            file_summary["num_branches"] = f.branches_total
            file_summary["num_partial_branches"] = f.partial_branches
            file_summary["covered_branches"] = f.branches_covered
            file_summary["missing_branches"] = len(f.missing_branches)
            file_summary["percent_branches_covered"] = br_pct
            file_summary["percent_branches_covered_display"] = format_percent_display(
                br_pct, precision
            )
            entry["executed_branches"] = [list(pair) for pair in f.executed_branches]
            entry["missing_branches"] = [list(pair) for pair in f.missing_branches]
        files_dict[f.path] = entry

    s = report.summary
    tot_pct = s.coverage_pct if s.coverage_pct is not None else 100.0
    tot_stmt_pct = s.statement_coverage_pct if s.statement_coverage_pct is not None else 100.0
    totals: dict[str, Any] = {
        "covered_lines": s.statements_covered,
        "num_statements": s.statements_total,
        "percent_covered": tot_pct,
        "percent_covered_display": format_percent_display(tot_pct, precision),
        "missing_lines": s.missing_lines,
        "excluded_lines": s.excluded_lines,
        "percent_statements_covered": tot_stmt_pct,
        "percent_statements_covered_display": format_percent_display(tot_stmt_pct, precision),
    }
    if has_arcs:
        tot_br_pct = s.branch_coverage_pct if s.branch_coverage_pct is not None else 100.0
        totals["num_branches"] = s.branches_total
        totals["num_partial_branches"] = s.partial_branches
        totals["covered_branches"] = s.branches_covered
        totals["missing_branches"] = s.missing_branches
        totals["percent_branches_covered"] = tot_br_pct
        totals["percent_branches_covered_display"] = format_percent_display(tot_br_pct, precision)

    return {
        "meta": {
            "format": 3,
            "version": report.coverage_version or "py-pytest-cov",
            "branch_coverage": has_arcs,
            "show_contexts": False,
        },
        "files": files_dict,
        "totals": totals,
    }


def _file_to_enaible_dict(f: FileCoverage) -> dict[str, Any]:
    reach_obj: dict[str, Any] | None = None
    if f.reachability is not None:
        reach_obj = {
            "level": f.reachability.level,
            "reached": f.reachability.reached,
            "module_name": f.reachability.module_name,
            "linked_test_count": len(f.reachability.linked_tests),
            "linked_tests": [
                {
                    "test_path": lk.test_path,
                    "reason": lk.reason,
                    "imported_module": lk.imported_module,
                    "via_facade": lk.via_facade,
                }
                for lk in f.reachability.linked_tests
            ],
            "harness_paradigms": list(f.reachability.harness_paradigms),
        }

    return {
        "path": f.path,
        "role": f.role,
        "status": f.status,
        "statements_total": f.statements_total,
        "statements_covered": f.statements_covered,
        "lines_total": f.lines_total,
        "lines_covered": f.lines_covered,
        "missing_lines": list(f.missing_lines),
        "excluded_lines": list(f.excluded_lines),
        "branches_total": f.branches_total,
        "branches_covered": f.branches_covered,
        "partial_branches": f.partial_branches,
        "coverage_pct": f.coverage_pct,
        "statement_coverage_pct": f.statement_coverage_pct,
        "branch_coverage_pct": f.branch_coverage_pct,
        "reachability": reach_obj,
        "classification_reason": f.classification_reason,
    }


def to_enaible_json(report: CoverageReport) -> dict[str, Any]:
    """Serialize CoverageReport to unified Enaible multi-language coverage schema."""
    s = report.summary
    prod_exec = [
        f
        for f in report.files
        if f.role == "production" and f.status != "non_executable"
    ]
    prod_reached = [
        f
        for f in prod_exec
        if f.reachability is not None and f.reachability.reached
    ]

    cfg_dict: dict[str, Any] | None = None
    if report.config is not None:
        cfg_dict = {
            "config_path": str(report.config.config_path) if report.config.config_path else None,
            "source": list(report.config.source),
            "source_pkgs": list(report.config.source_pkgs),
            "omit": list(report.config.omit),
            "include": list(report.config.include),
            "branch": report.config.branch,
            "fail_under": report.config.fail_under,
        }

    return {
        "tool": "py-pytest-cov",
        "language": "python",
        "mode": report.mode,
        "format_source": report.format_source,
        "repo_root": str(report.repo_root) if report.repo_root is not None else None,
        "artifacts": list(report.artifacts),
        "config": cfg_dict,
        "summary": {
            "files_total": s.files_total,
            "files_measured": s.files_measured,
            "files_unmeasured": s.files_unmeasured,
            "files_non_executable": s.files_non_executable,
            "test_files": s.test_files,
            "test_helper_files": s.test_helper_files,
            "executable_production_files": len(prod_exec),
            "reached_production_files": len(prod_reached),
            "statements_total": s.statements_total,
            "statements_covered": s.statements_covered,
            "lines_total": s.statements_total,
            "lines_covered": s.statements_covered,
            "missing_lines": s.missing_lines,
            "excluded_lines": s.excluded_lines,
            "branches_total": s.branches_total,
            "branches_covered": s.branches_covered,
            "missing_branches": s.missing_branches,
            "partial_branches": s.partial_branches,
            "has_arcs": s.has_arcs,
            "coverage_pct": s.coverage_pct,
            "statement_coverage_pct": s.statement_coverage_pct,
            "branch_coverage_pct": s.branch_coverage_pct,
        },
        "diagnostics": {
            "warnings": list(report.diagnostics.warnings),
            "harness_paradigms": list(report.diagnostics.harness_paradigms),
            "facade_links": report.diagnostics.facade_links,
            "direct_import_links": report.diagnostics.direct_import_links,
            "dynamic_importlib_links": report.diagnostics.dynamic_importlib_links,
            "component_mirror_links": report.diagnostics.component_mirror_links,
            "pytester_test_files": report.diagnostics.pytester_test_files,
            "scoped_mirror_links": report.diagnostics.scoped_mirror_links,
            "unlinked_test_files": report.diagnostics.unlinked_test_files,
            "package_roots": list(report.diagnostics.package_roots),
            "unreadable_files": list(report.diagnostics.unreadable_files),
        },
        "files": [_file_to_enaible_dict(f) for f in report.files],
    }


def format_text_report(
    report: CoverageReport,
    *,
    show_missing: bool = False,
) -> str:
    """Format a human-readable ``coverage report``-style summary table."""
    measured = [f for f in report.files if f.status == "measured"]
    precision = report.config.precision if report.config is not None else 0

    if not measured:
        s = report.summary
        prod_exec = sum(
            1 for f in report.files if f.role == "production" and f.status != "non_executable"
        )
        prod_reached = sum(
            1
            for f in report.files
            if f.role == "production"
            and f.status != "non_executable"
            and f.reachability is not None
            and f.reachability.reached
        )
        lines = [
            f"Mode: {report.mode} (no runtime coverage artifacts found)",
            f"Executable production files: {prod_exec} ({prod_reached} statically reached)",
            f"Non-executable Python files excluded: {s.files_non_executable}",
            f"Test files: {s.test_files} (helpers: {s.test_helper_files})",
        ]
        if report.diagnostics.harness_paradigms:
            lines.append(f"Harnesses: {', '.join(report.diagnostics.harness_paradigms)}")
        return "\n".join(lines) + "\n"

    has_arcs = report.summary.has_arcs
    name_width = max(len("Name"), *(len(f.path) for f in measured))

    header = f"{'Name':<{name_width}}  {'Stmts':>6}  {'Miss':>6}"
    if has_arcs:
        header += f"  {'Branch':>6}  {'BrPart':>6}"
    header += f"  {'Cover':>6}"
    if show_missing:
        header += "   Missing"

    sep = "-" * len(header)
    out: list[str] = [header, sep]

    for f in measured:
        pct = f.coverage_pct if f.coverage_pct is not None else 100.0
        pct_str = format_percent_display(pct, precision) + "%"
        row = f"{f.path:<{name_width}}  {f.statements_total:>6}  {len(f.missing_lines):>6}"
        if has_arcs:
            row += f"  {f.branches_total:>6}  {f.partial_branches:>6}"
        row += f"  {pct_str:>6}"
        if show_missing and f.missing_lines:
            row += f"   {_format_missing_ranges(f.missing_lines)}"
        out.append(row)

    s = report.summary
    tot_pct = s.coverage_pct if s.coverage_pct is not None else 100.0
    tot_pct_str = format_percent_display(tot_pct, precision) + "%"
    total_row = f"{'TOTAL':<{name_width}}  {s.statements_total:>6}  {s.missing_lines:>6}"
    if has_arcs:
        total_row += f"  {s.branches_total:>6}  {s.partial_branches:>6}"
    total_row += f"  {tot_pct_str:>6}"
    out.extend([sep, total_row])
    return "\n".join(out) + "\n"
