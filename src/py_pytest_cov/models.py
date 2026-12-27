"""Core data models for py-pytest-cov."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

CoverageMode = Literal["runtime", "static_reachability", "hybrid"]
FileStatus = Literal["measured", "unmeasured", "non_executable"]
FileRole = Literal[
    "production",
    "test",
    "test_helper",
    "migration",
    "benchmark",
    "docs",
    "example",
    "script",
    "non_executable",
]
ReachabilityLevel = Literal[
    "direct_import",
    "facade_reexport",
    "dynamic_importlib",
    "component_mirror",
    "pytester_harness",
    "scoped_mirror",
    "unreached",
]

DEFAULT_EXCLUDE_LINES: tuple[str, ...] = (
    r"(?i)#\s*pragma[:\s]?\s*no\s*cover",
    r"^\s*(((async )?def .*?)?[\])]+(\s*->.*?)?:\s*)?\.\.\.\s*(#|$)",
    r"^\s*if (typing\.)?TYPE_CHECKING:",
)

DEFAULT_PARTIAL_BRANCHES: tuple[str, ...] = (
    r"(?i)#\s*pragma[:\s]?\s*no\s*branch",
)

DEFAULT_PARTIAL_ALWAYS: tuple[str, ...] = (
    r"^\s*while (True|1|False|0):",
    r"^\s*if (True|1|False|0):",
)


@dataclass(frozen=True)
class CoverageConfig:
    """Normalized coverage.py / pytest-cov configuration."""

    config_path: Path | None = None
    config_root: Path | None = None
    source: tuple[str, ...] = ()
    source_pkgs: tuple[str, ...] = ()
    omit: tuple[str, ...] = ()
    include: tuple[str, ...] = ()
    run_omit: tuple[str, ...] = ()
    run_include: tuple[str, ...] = ()
    report_omit: tuple[str, ...] = ()
    report_include: tuple[str, ...] = ()
    branch: bool = False
    relative_files: bool = False
    data_file: str = ".coverage"
    parallel: bool = False
    exclude_lines: tuple[str, ...] = DEFAULT_EXCLUDE_LINES
    partial_branches: tuple[str, ...] = DEFAULT_PARTIAL_BRANCHES
    partial_always: tuple[str, ...] = DEFAULT_PARTIAL_ALWAYS
    fail_under: float | None = None
    precision: int = 0
    show_missing: bool = False
    skip_covered: bool = False
    skip_empty: bool = False
    ignore_errors: bool = False
    paths: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class TestLink:
    """Link from a test file to a production file."""

    test_path: str
    reason: ReachabilityLevel
    imported_module: str | None = None
    via_facade: str | None = None


@dataclass(frozen=True)
class ReachabilityInfo:
    """Static AST reachability metadata for a production file."""

    level: ReachabilityLevel = "unreached"
    reached: bool = False
    linked_tests: tuple[TestLink, ...] = ()
    harness_paradigms: tuple[str, ...] = ()
    module_name: str | None = None


@dataclass(frozen=True)
class FileCoverage:
    """Coverage and classification record for a single file."""

    path: str
    role: FileRole = "production"
    status: FileStatus = "unmeasured"
    statements_total: int = 0
    statements_covered: int = 0
    missing_lines: tuple[int, ...] = ()
    executed_lines: tuple[int, ...] = ()
    excluded_lines: tuple[int, ...] = ()
    branches_total: int = 0
    branches_covered: int = 0
    partial_branches: int = 0
    executed_branches: tuple[tuple[int, int], ...] = ()
    missing_branches: tuple[tuple[int, int], ...] = ()
    has_arcs: bool = False
    coverage_pct: float | None = None
    statement_coverage_pct: float | None = None
    branch_coverage_pct: float | None = None
    reachability: ReachabilityInfo | None = None
    classification_reason: str = ""
    contexts: tuple[str, ...] = ()

    @property
    def lines_total(self) -> int:
        return self.statements_total

    @property
    def lines_covered(self) -> int:
        return self.statements_covered


@dataclass(frozen=True)
class CoverageSummary:
    """Aggregate coverage summary across measured files."""

    files_total: int = 0
    files_measured: int = 0
    files_unmeasured: int = 0
    files_non_executable: int = 0
    test_files: int = 0
    test_helper_files: int = 0
    statements_total: int = 0
    statements_covered: int = 0
    missing_lines: int = 0
    excluded_lines: int = 0
    branches_total: int = 0
    branches_covered: int = 0
    missing_branches: int = 0
    partial_branches: int = 0
    has_arcs: bool = False
    coverage_pct: float | None = None
    statement_coverage_pct: float | None = None
    branch_coverage_pct: float | None = None


@dataclass(frozen=True)
class AnalysisDiagnostics:
    """Structured diagnostic information about discovery, harnesses, and warnings."""

    warnings: tuple[str, ...] = ()
    harness_paradigms: tuple[str, ...] = ()
    facade_links: int = 0
    direct_import_links: int = 0
    dynamic_importlib_links: int = 0
    component_mirror_links: int = 0
    pytester_test_files: int = 0
    scoped_mirror_links: int = 0
    unlinked_test_files: int = 0
    package_roots: tuple[str, ...] = ()
    unreadable_files: tuple[str, ...] = ()


@dataclass(frozen=True)
class CoverageReport:
    """Complete coverage and/or static reachability report."""

    mode: CoverageMode
    files: tuple[FileCoverage, ...]
    summary: CoverageSummary
    repo_root: Path | None = None
    artifacts: tuple[str, ...] = ()
    config: CoverageConfig | None = None
    format_source: str = "sqlite"
    coverage_version: str | None = None
    diagnostics: AnalysisDiagnostics = field(default_factory=AnalysisDiagnostics)

    def file_map(self) -> dict[str, FileCoverage]:
        """Return files indexed by normalized path."""
        return {f.path: f for f in self.files}


def compute_percent(
    covered_lines: int,
    num_statements: int,
    covered_branches: int = 0,
    num_branches: int = 0,
    *,
    has_arcs: bool = False,
) -> tuple[float, float, float | None]:
    """Compute coverage.py-compatible (combined_pct, statement_pct, branch_pct).

    Follows coverage.py semantics:
    - When denominator is 0, percent is 100.0 (for statements/combined).
    - When has_arcs is True, combined percent = (covered_lines + covered_branches) /
      (num_statements + num_branches) * 100.
    - When has_arcs is False, combined percent == statement percent.
    """
    stmt_pct = 100.0 if num_statements == 0 else (covered_lines / num_statements) * 100.0
    if has_arcs:
        branch_pct: float | None = (
            100.0 if num_branches == 0 else (covered_branches / num_branches) * 100.0
        )
        denom = num_statements + num_branches
        combined_pct = (
            100.0 if denom == 0 else ((covered_lines + covered_branches) / denom) * 100.0
        )
    else:
        branch_pct = None
        combined_pct = stmt_pct
    return combined_pct, stmt_pct, branch_pct


def format_percent_display(pct: float, precision: int = 0) -> str:
    """Format percentage display string identically to coverage.py."""
    if precision <= 0:
        if 0.0 < pct < 1.0:
            return "1" if pct >= 0.5 else "0"
        return f"{pct:.0f}"
    return f"{pct:.{precision}f}"


def summarize_files(
    files: tuple[FileCoverage, ...],
    *,
    has_arcs: bool | None = None,
) -> CoverageSummary:
    """Compute aggregate CoverageSummary from per-file records."""
    measured = [f for f in files if f.status == "measured"]
    unmeasured = [f for f in files if f.status == "unmeasured" and f.role == "production"]
    non_exec = [f for f in files if f.status == "non_executable"]
    tests = [f for f in files if f.role == "test"]
    test_helpers = [f for f in files if f.role == "test_helper"]

    stmts_total = sum(f.statements_total for f in measured)
    stmts_cov = sum(f.statements_covered for f in measured)
    missing_lines = sum(len(f.missing_lines) for f in measured)
    excluded_lines = sum(len(f.excluded_lines) for f in measured)
    branches_total = sum(f.branches_total for f in measured)
    branches_cov = sum(f.branches_covered for f in measured)
    missing_branches = sum(len(f.missing_branches) for f in measured)
    partial_branches = sum(f.partial_branches for f in measured)

    effective_arcs = (
        has_arcs if has_arcs is not None else any(f.has_arcs for f in measured)
    )

    if measured:
        combined_pct, stmt_pct, branch_pct = compute_percent(
            stmts_cov,
            stmts_total,
            branches_cov,
            branches_total,
            has_arcs=effective_arcs,
        )
    else:
        combined_pct = None
        stmt_pct = None
        branch_pct = None

    return CoverageSummary(
        files_total=len(files),
        files_measured=len(measured),
        files_unmeasured=len(unmeasured),
        files_non_executable=len(non_exec),
        test_files=len(tests),
        test_helper_files=len(test_helpers),
        statements_total=stmts_total,
        statements_covered=stmts_cov,
        missing_lines=missing_lines,
        excluded_lines=excluded_lines,
        branches_total=branches_total,
        branches_covered=branches_cov,
        missing_branches=missing_branches,
        partial_branches=partial_branches,
        has_arcs=effective_arcs,
        coverage_pct=combined_pct,
        statement_coverage_pct=stmt_pct,
        branch_coverage_pct=branch_pct,
    )
