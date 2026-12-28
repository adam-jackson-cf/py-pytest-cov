# Changelog

All notable changes to `py-pytest-cov` are documented in this file.

## [0.3.1] - 2026-12-28

### Fixed
- `discover_coverage_artifacts`: removed the silent `max_depth=3` default cap (now `max_depth: int | None = None`, discovering artifacts at any depth while honoring skip dirs and symlink containment) and emit a diagnostic warning whenever an explicit `max_depth` prunes deeper directories.
- `detect_python_coverage_command` & `collect_coverage`: record diagnostic warnings when candidate Python/uv interpreter probes time out instead of silently swallowing `TimeoutExpired`.

## [0.3.0] - 2026-12-28

### Added
- Opt-in runtime coverage collection hook: `collect_coverage(...)`, `detect_python_coverage_command(...)`, `CoverageCollectionResult`, and `run_tests: bool = False` (plus `timeout_seconds` and `runner_command`) on `analyze_repository(...)` and `py-pytest-cov analyze --run-tests`.
- Strictly opt-in (`run_tests=False` by default), writes coverage SQLite/JSON/cache files only to a temporary directory (zero untracked artifacts left in target repo), and fails closed with structured warnings (`coverage_pct=None`) when the runner is missing, times out, or fails.

## [0.2.0] - 2026-12-28

### Added
- `compute_static_reachability(prod_texts, test_texts, *, max_transitive_depth=3)`: pure in-memory AST static reachability helper (zero filesystem I/O) for consumers with centralized file walkers and exclusion policies.

### Fixed
- `analyze_repository_reachability`: skip symlinked directories and files (`followlinks=False` + `is_symlink()` checks) and enforce strict `resolved.is_relative_to(repo_root)` containment before reading any Python source file.

## [0.1.3] - 2026-12-28

### Fixed
- `discover_coverage_artifacts`: skip symlinked files and directories and enforce `repo_root` containment before sniffing SQLite headers or returning candidate artifact paths.
- `load_coverage_config`: tolerate non-UTF-8 config files (`UnicodeDecodeError`) and malformed TOML `precision`/`fail_under` values (rejecting booleans for `fail_under` and falling back cleanly instead of aborting).

## [0.1.2] - 2026-12-28

### Fixed
- `parse_coverage_sqlite`: wrap `sqlite3.Error` (corrupt, truncated, or legacy v4 text `.coverage` files) into `ValueError`, open via percent-encoded `Path.as_uri()` with `?mode=ro&immutable=1` (handling `?`, `#`, `%` in paths), and reject symlinked `-wal`/`-shm`/`-journal` sidecars.
- `parse_coverage_json`: validate JSON root is a dict (raising `ValueError` instead of `AttributeError` on list/string roots) and decode using `utf-8-sig` to tolerate UTF-8 BOM.
- `parse_coverage_sqlite` & `load_coverage_config`: enforce strict `repo_root` containment (`resolved.is_relative_to(repo_root)`) when resolving source files and discovering/loading relative config files, removing CWD fallbacks and rejecting symlinks escaping `repo_root`.
- `remap_path_with_config`: normalize `..` segments before probing repo files and handle Windows drive prefixes (`C:\...`) cleanly on POSIX without escaping `repo_root`.

## [0.1.1] - 2026-12-28

### Fixed
- `parse_coverage_json`: reject booleans (`True`/`False`) and non-positive integers in `executed_lines`, `missing_lines`, `excluded_lines`, branch arc pairs, and summary counts.
- `parse_cobertura_xml`: reject unsafe `<!DOCTYPE` and `<!ENTITY` declarations (raising `UnsafeXmlError`, a `ValueError` subclass) before XML parsing, covering UTF-8 and UTF-16 inputs.
- `parse_cobertura_xml`: resolve relative `<sources><source>` entries against `repo_root` (instead of process CWD) and normalize CI/Docker `<source>` prefixes cleanly.

## [0.1.0] - 2026-12-27

### Added
- Zero-dependency pure-Python 3.12+ `.coverage` SQLite v7 reader (`line_bits` bitmap decoder and `arc` branch reader) and `.coverage.*` parallel shard combiner.
- Configuration loader for `pyproject.toml`, `.coveragerc`, `setup.cfg`, and `tox.ini` (`source`, `source_pkgs`, `omit`, `include`, `exclude_lines`, `exclude_also`, `fail_under`, `[paths]` remapping).
- Exact CPython bytecode + AST executable statement, branch arc, and block exclusion analyzer achieving 0.00 pp differential parity against `coverage.py`.
- Parsers and mergers for `coverage.json`, Cobertura `coverage.xml`, and `lcov.info`.
- AST-accurate Python module graph, nested `*/src/` + `__init__.py` resolution, transitive `__init__.py` re-export facade traversal, dynamic harness detection (`importlib`, `pytester`, component mirrors), and path-role hygiene.
- `py-pytest-cov` CLI (`report`, `combine`, `check`, `analyze`) and Enaible/coverage JSON formatters.
