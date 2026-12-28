# Changelog

All notable changes to `py-pytest-cov` are documented in this file.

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
