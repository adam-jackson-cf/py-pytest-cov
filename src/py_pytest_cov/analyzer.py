"""High-level repository coverage and AST reachability analyzer."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from .config import is_in_source_scope, load_coverage_config
from .models import (
    AnalysisDiagnostics,
    CoverageConfig,
    CoverageMode,
    CoverageReport,
    FileCoverage,
    FileStatus,
    summarize_files,
)
from .parsers import (
    merge_reports,
    parse_cobertura_xml,
    parse_coverage_json,
    parse_lcov,
)
from .reachability import SKIP_DIRS, analyze_repository_reachability
from .runner import DEFAULT_RUNNER_TIMEOUT_SECONDS, collect_coverage
from .sqlite_reader import combine_coverage_sqlite

_WELL_KNOWN_ARTIFACT_NAMES: tuple[str, ...] = (
    "coverage.json",
    "coverage-summary.json",
    "coverage.xml",
    "cobertura.xml",
    "lcov.info",
)


def _is_sqlite_coverage_file(path: Path) -> bool:
    """Sniff SQLite magic header so `.coverage` / `.coverage.*` shards are recognized safely."""
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open("rb") as fh:
            header = fh.read(16)
        return header == b"SQLite format 3\x00"
    except OSError:
        return False


def _resolve_contained_non_symlink(candidate: Path, root: Path) -> Path | None:
    """Return resolved file path iff candidate is not a symlink and stays strictly within root."""
    try:
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_file() or not resolved.is_relative_to(root):
        return None
    return resolved


def discover_coverage_artifacts(
    repo_root: Path,
    *,
    config: CoverageConfig | None = None,
    max_depth: int | None = None,
    warnings: list[str] | None = None,
) -> list[Path]:
    """Discover runtime coverage artifacts in ``repo_root`` (root + monorepo subpackages).

    Discovers:
    - Configured ``data_file`` (default ``.coverage``) and parallel shards ``.coverage.*``
    - ``coverage.json``, ``coverage-summary.json``, ``coverage.xml``, ``cobertura.xml``, ``lcov.info``

    By default (``max_depth=None``), walks the full repository tree while pruning
    standard skip directories (``SKIP_DIRS``), ``*.egg-info``, and symlinked
    directories/files. When a caller explicitly sets ``max_depth`` and deeper
    non-skipped directories are pruned, appends a diagnostic warning to ``warnings``
    if provided.
    """
    if max_depth is not None and max_depth < 0:
        raise ValueError("max_depth must be >= 0 or None")

    root = repo_root.resolve()
    found: list[Path] = []
    seen: set[Path] = set()
    pruned_dirs = 0

    def add_if_contained(p: Path, *, require_sqlite: bool = False) -> None:
        safe = _resolve_contained_non_symlink(p, root)
        if safe is None or safe in seen:
            return
        if require_sqlite and not _is_sqlite_coverage_file(safe):
            return
        seen.add(safe)
        found.append(safe)

    # Check configured data_file first (strictly contained, non-symlink)
    if config and config.data_file:
        df = Path(config.data_file)
        if not df.is_absolute():
            df = (config.config_root or root) / df
        add_if_contained(df, require_sqlite=True)

    root_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur = Path(dirpath)
        depth = len(cur.parts) - root_depth
        eligible_dirs = [
            d
            for d in dirnames
            if d not in SKIP_DIRS
            and not d.endswith(".egg-info")
            and not (cur / d).is_symlink()
        ]
        if max_depth is not None and depth >= max_depth:
            pruned_dirs += len(eligible_dirs)
            dirnames[:] = []
        else:
            dirnames[:] = eligible_dirs

        for fname in sorted(filenames):
            cand = cur / fname
            if fname == ".coverage" or fname.startswith(".coverage."):
                add_if_contained(cand, require_sqlite=True)
            elif fname in _WELL_KNOWN_ARTIFACT_NAMES:
                add_if_contained(cand, require_sqlite=False)

    if pruned_dirs > 0 and warnings is not None and max_depth is not None:
        noun = "directory" if pruned_dirs == 1 else "directories"
        warnings.append(
            f"Coverage artifact discovery stopped at max_depth={max_depth}; "
            f"pruned {pruned_dirs} deeper {noun}."
        )

    return found


def _load_artifacts(
    artifacts: Sequence[Path],
    *,
    repo_root: Path,
    config: CoverageConfig,
    apply_filters: bool,
) -> tuple[CoverageReport | None, list[str]]:
    """Parse and combine heterogeneous coverage artifacts (.coverage SQLite, JSON, XML, LCOV)."""
    sqlite_paths: list[Path] = []
    other_paths: list[Path] = []
    warnings: list[str] = []

    for p in artifacts:
        if _is_sqlite_coverage_file(p):
            sqlite_paths.append(p)
        else:
            other_paths.append(p)

    reports: list[CoverageReport] = []

    if sqlite_paths:
        reports.append(
            combine_coverage_sqlite(
                sqlite_paths,
                config=config,
                repo_root=repo_root,
                apply_filters=apply_filters,
            )
        )

    for p in other_paths:
        suffix = p.suffix.lower()
        try:
            if suffix == ".json":
                reports.append(parse_coverage_json(p, repo_root=repo_root, config=config))
            elif suffix == ".xml":
                reports.append(parse_cobertura_xml(p, repo_root=repo_root, config=config))
            elif suffix == ".info" or p.name.endswith("lcov.info"):
                reports.append(parse_lcov(p, repo_root=repo_root, config=config))
            else:
                warnings.append(f"Unrecognized coverage artifact format skipped: {p}")
        except Exception as exc:
            warnings.append(f"Failed to parse coverage artifact '{p}': {exc}")

    if not reports:
        return None, warnings

    merged = merge_reports(reports)
    return merged, warnings


def analyze_repository(
    repo_root: Path | str,
    *,
    artifacts: Sequence[Path | str] | None = None,
    config: CoverageConfig | None = None,
    config_file: Path | str | None = None,
    apply_config_filters: bool = True,
    include_reachability: bool = True,
    run_tests: bool = False,
    timeout_seconds: float = DEFAULT_RUNNER_TIMEOUT_SECONDS,
    runner_command: Sequence[str] | None = None,
) -> CoverageReport:
    """Analyze a Python repository using runtime coverage artifacts and/or AST reachability.

    Strict epistemic separation:
    - Runtime line/branch percentages (`coverage_pct`) are ONLY reported for files
      measured in real runtime artifacts (`status="measured"`).
    - Files outside an artifact's `source`/`include` scope — or when no runtime
      artifact exists — remain `status="unmeasured"` with `coverage_pct=None`
      (NEVER fabricated as `0% critical` or fake static percentages!).
    - Non-executable files (empty, docstring-only, pure re-export `__init__.py`,
      `.pyi` stubs) are marked `status="non_executable"` and excluded from
      executable production denominators.
    - Test execution is strictly opt-in (`run_tests=False` by default). When
      ``run_tests=True`` and no existing artifact is found, tests run into a
      temporary directory and fail closed with diagnostic warnings on error or
      timeout.
    """
    root = Path(repo_root).resolve()
    eff_config = (
        config
        if config is not None
        else load_coverage_config(root, config_file=config_file)
    )

    discovery_warnings: list[str] = []
    if artifacts is not None:
        artifact_paths = [
            (Path(a) if Path(a).is_absolute() else (root / a)).resolve()
            for a in artifacts
        ]
    else:
        artifact_paths = discover_coverage_artifacts(
            root, config=eff_config, warnings=discovery_warnings
        )

    runtime_report: CoverageReport | None = None
    extra_warnings: list[str] = list(discovery_warnings)
    if artifact_paths:
        runtime_report, load_warnings = _load_artifacts(
            artifact_paths,
            repo_root=root,
            config=eff_config,
            apply_filters=apply_config_filters,
        )
        extra_warnings.extend(load_warnings)
    elif run_tests:
        collected = collect_coverage(
            root,
            config=eff_config,
            timeout_seconds=timeout_seconds,
            command=runner_command,
            apply_config_filters=apply_config_filters,
        )
        extra_warnings.extend(collected.warnings)
        runtime_report = collected.report

    reach_result = analyze_repository_reachability(root) if include_reachability else None

    # Build unified per-file records preserving strict epistemic separation.
    measured_by_path: dict[str, FileCoverage] = (
        runtime_report.file_map() if runtime_report is not None else {}
    )
    records: list[FileCoverage] = []
    seen_paths: set[str] = set()

    if reach_result is not None:
        for rel in sorted(reach_result.files):
            disc = reach_result.files[rel]
            reach_info = reach_result.reachability.get(rel)
            measured = measured_by_path.get(rel)

            if measured is not None:
                # Runtime measured file! Attach static role & reachability metadata.
                records.append(
                    replace(
                        measured,
                        role=disc.role,
                        reachability=reach_info,
                    )
                )
                seen_paths.add(rel)
                continue

            # Not in runtime artifact (or no runtime artifact at all)
            if disc.role == "production":
                if disc.is_non_executable:
                    records.append(
                        FileCoverage(
                            path=rel,
                            role="production",
                            status="non_executable",
                            coverage_pct=None,
                            statement_coverage_pct=None,
                            branch_coverage_pct=None,
                            reachability=reach_info,
                            classification_reason=disc.non_executable_reason or "non_executable",
                        )
                    )
                else:
                    in_scope = is_in_source_scope(rel, eff_config, root)
                    reason = (
                        "outside_coverage_source_scope"
                        if runtime_report is not None and not in_scope
                        else (
                            "unmeasured_in_partial_artifact"
                            if runtime_report is not None
                            else disc.classification_reason
                        )
                    )
                    records.append(
                        FileCoverage(
                            path=rel,
                            role="production",
                            status="unmeasured",
                            coverage_pct=None,
                            statement_coverage_pct=None,
                            branch_coverage_pct=None,
                            reachability=reach_info,
                            classification_reason=reason,
                        )
                    )
                seen_paths.add(rel)
            else:
                # Test, test_helper, migration, benchmark, docs, example, script, .pyi
                status: FileStatus = (
                    "non_executable" if disc.role == "non_executable" else "unmeasured"
                )
                records.append(
                    FileCoverage(
                        path=rel,
                        role=disc.role,
                        status=status,
                        coverage_pct=None,
                        statement_coverage_pct=None,
                        branch_coverage_pct=None,
                        classification_reason=disc.classification_reason,
                    )
                )
                seen_paths.add(rel)

    # Add any measured files not seen in static walk (e.g., remapped or external paths)
    for rel, measured in sorted(measured_by_path.items()):
        if rel not in seen_paths:
            records.append(measured)

    records.sort(key=lambda r: r.path)
    files_tuple = tuple(records)

    has_measured = any(f.status == "measured" for f in files_tuple)
    has_unmeasured_prod = any(
        f.status == "unmeasured" and f.role == "production" for f in files_tuple
    )

    mode: CoverageMode
    if has_measured and has_unmeasured_prod:
        mode = "hybrid"
    elif has_measured:
        mode = "runtime"
    else:
        mode = "static_reachability"

    has_arcs = runtime_report.summary.has_arcs if runtime_report is not None else False
    summary = summarize_files(files_tuple, has_arcs=has_arcs)

    # Combine diagnostics
    all_warnings: list[str] = list(extra_warnings)
    if runtime_report is not None:
        all_warnings.extend(runtime_report.diagnostics.warnings)

    if reach_result is not None:
        base_diag = reach_result.diagnostics
        diagnostics = replace(
            base_diag,
            warnings=tuple(dict.fromkeys((*base_diag.warnings, *all_warnings))),
        )
    else:
        diagnostics = AnalysisDiagnostics(warnings=tuple(dict.fromkeys(all_warnings)))

    return CoverageReport(
        mode=mode,
        files=files_tuple,
        summary=summary,
        repo_root=root,
        artifacts=runtime_report.artifacts if runtime_report is not None else (),
        config=eff_config,
        format_source=runtime_report.format_source if runtime_report is not None else "static_ast",
        coverage_version=runtime_report.coverage_version if runtime_report is not None else None,
        diagnostics=diagnostics,
    )
