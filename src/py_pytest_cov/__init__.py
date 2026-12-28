"""Zero-dependency pure-Python 3.12+ coverage.py / pytest-cov analyzer."""

from __future__ import annotations

__version__ = "0.3.1"

from .analyzer import analyze_repository, discover_coverage_artifacts
from .ast_analyzer import SourceAnalysis, analyze_python_statements
from .config import (
    file_matches_config_filters,
    is_in_source_scope,
    load_coverage_config,
    remap_path_with_config,
)
from .formatters import format_text_report, to_coverage_json, to_enaible_json
from .models import (
    DEFAULT_EXCLUDE_LINES,
    DEFAULT_PARTIAL_ALWAYS,
    DEFAULT_PARTIAL_BRANCHES,
    AnalysisDiagnostics,
    CoverageConfig,
    CoverageMode,
    CoverageReport,
    CoverageSummary,
    FileCoverage,
    FileRole,
    FileStatus,
    ReachabilityInfo,
    ReachabilityLevel,
    TestLink,
)
from .parsers import (
    UnsafeXmlError,
    merge_reports,
    parse_cobertura_xml,
    parse_coverage_json,
    parse_lcov,
)
from .reachability import (
    RepoReachabilityResult,
    analyze_repository_reachability,
    compute_static_reachability,
)
from .runner import (
    DEFAULT_RUNNER_TIMEOUT_SECONDS,
    CoverageCollectionResult,
    collect_coverage,
    detect_python_coverage_command,
)
from .sqlite_reader import (
    combine_coverage_sqlite,
    numbits_to_nums,
    nums_to_numbits,
    parse_coverage_sqlite,
)

__all__ = [
    "DEFAULT_EXCLUDE_LINES",
    "DEFAULT_PARTIAL_ALWAYS",
    "DEFAULT_PARTIAL_BRANCHES",
    "DEFAULT_RUNNER_TIMEOUT_SECONDS",
    "AnalysisDiagnostics",
    "CoverageCollectionResult",
    "CoverageConfig",
    "CoverageMode",
    "CoverageReport",
    "CoverageSummary",
    "FileCoverage",
    "FileRole",
    "FileStatus",
    "ReachabilityInfo",
    "ReachabilityLevel",
    "RepoReachabilityResult",
    "SourceAnalysis",
    "TestLink",
    "UnsafeXmlError",
    "__version__",
    "analyze_python_statements",
    "analyze_repository",
    "analyze_repository_reachability",
    "collect_coverage",
    "combine_coverage_sqlite",
    "compute_static_reachability",
    "detect_python_coverage_command",
    "discover_coverage_artifacts",
    "file_matches_config_filters",
    "format_text_report",
    "is_in_source_scope",
    "load_coverage_config",
    "merge_reports",
    "numbits_to_nums",
    "nums_to_numbits",
    "parse_cobertura_xml",
    "parse_coverage_json",
    "parse_coverage_sqlite",
    "parse_lcov",
    "remap_path_with_config",
    "to_coverage_json",
    "to_enaible_json",
]
