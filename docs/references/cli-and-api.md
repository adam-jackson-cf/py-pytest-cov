# CLI and Python API Reference

## CLI Commands (`py-pytest-cov` / `python -m py_pytest_cov`)

### `py-pytest-cov report [ARTIFACT]`
Reads a `.coverage` SQLite database, `coverage.json`, Cobertura `coverage.xml`, or `lcov.info` file and prints a report.

- `--repo-root DIR`: Repository root for path normalization and config lookup.
- `--config PATH`: Explicit `.coveragerc`, `pyproject.toml`, `setup.cfg`, or `tox.ini`.
- `--no-config-filters`: Ignore `include`/`omit` filters from config.
- `-m, --show-missing`: Display missing line ranges in the text table.
- `--json`: Emit `coverage json` format.
- `--enaible-json`: Emit unified Enaible multi-language JSON format.
- `-o, --output PATH`: Write output to a file instead of stdout.

### `py-pytest-cov combine ARTIFACTS...`
Combines multiple `.coverage.*` SQLite shards or heterogeneous JSON/XML/LCOV coverage artifacts.

### `py-pytest-cov check [TARGET]`
Evaluates runtime coverage against `fail_under` from config or `--fail-under PCT`. Exits `0` on pass, `1` when below threshold, `2` on missing artifact or error.

### `py-pytest-cov analyze [REPO]`
Auto-discovers coverage artifacts and configuration in `REPO`, combines runtime measurements with AST-accurate module/facade reachability, and prints a report.

- `--artifact PATH` (repeatable): Explicit artifact paths instead of auto-discovery.
- `--config PATH`: Explicit coverage configuration file.
- `--no-config-filters`: Report all measured files regardless of config `include`/`omit`.
- `--no-reachability`: Skip AST static reachability graph.
- `--run-tests`: Opt-in runtime coverage collection into a temporary directory when no coverage artifact is present (off by default).
- `--timeout SECONDS`: Wall-clock timeout for `--run-tests` (default `300.0`).
- `--runner-cmd CMD`: Optional custom command override for `--run-tests` (parsed via `shlex`, executed with `shell=False`).
- `--json`: Emit unified Enaible JSON format.
- `--coverage-json`: Emit `coverage json` format.
- `--fail-under PCT`: Exit `1` if measured runtime `coverage_pct` is below `PCT`.

---

## Python API (`import py_pytest_cov`)

- `load_coverage_config(repo_root, *, config_file=None) -> CoverageConfig`
- `parse_coverage_sqlite(path, *, config=None, repo_root=None, apply_filters=True) -> CoverageReport`
- `combine_coverage_sqlite(paths, *, config=None, repo_root=None, apply_filters=True) -> CoverageReport`
- `parse_coverage_json(path, *, repo_root=None, config=None) -> CoverageReport`
- `parse_cobertura_xml(path, *, repo_root=None, config=None) -> CoverageReport`
- `parse_lcov(path, *, repo_root=None, config=None) -> CoverageReport`
- `merge_reports(reports) -> CoverageReport`
- `analyze_python_statements(source, *, filename="<string>", exclude_lines=..., partial_branches=..., partial_always=...) -> SourceAnalysis`
- `analyze_repository_reachability(repo_root, *, max_transitive_depth=None) -> RepoReachabilityResult`
- `compute_static_reachability(prod_texts, test_texts, *, max_transitive_depth=3) -> dict[str, ReachabilityInfo]`
- `collect_coverage(repo_root, *, config=None, config_file=None, timeout_seconds=300.0, command=None, apply_config_filters=True, allow_test_failures=False) -> CoverageCollectionResult`
- `detect_python_coverage_command(repo_root, *, data_file, pytest_cache, config=None) -> tuple[tuple[str, ...], str]`
- `analyze_repository(repo_root, *, artifacts=None, config=None, config_file=None, apply_config_filters=True, include_reachability=True, run_tests=False, timeout_seconds=300.0, runner_command=None) -> CoverageReport`
- `to_coverage_json(report) -> dict[str, Any]`
- `to_enaible_json(report) -> dict[str, Any]`
- `format_text_report(report, *, show_missing=False) -> str`
