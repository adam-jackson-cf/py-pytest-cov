<div align="center">

<h1>py-pytest-cov</h1>

**Zero-dependency pure-Python 3.12+ `coverage.py` / `pytest-cov` artifact reader, config loader, and AST reachability analyzer.**

![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)
![Zero Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)
![CLI: py-pytest-cov](https://img.shields.io/badge/cli-py--pytest--cov-informational)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

</div>

## Quick Install

Prerequisites:

- Python `>=3.12`
- `pip` (or `uv`)

Install from PyPI:

```bash
pip install py-pytest-cov
```

## Quick Start

Analyze a Python repository (automatically reading `.coverage` / `.coverage.*` SQLite databases, `coverage.json`, Cobertura `coverage.xml`, `lcov.info`, and `[tool.coverage]` / `.coveragerc` / `setup.cfg` rules alongside AST reachability):

```bash
py-pytest-cov analyze . --json
```

Read a `.coverage` SQLite database directly in-process with zero external dependencies and exact `coverage.py` statement and branch parity:

```python
from pathlib import Path
import py_pytest_cov

report = py_pytest_cov.parse_coverage_sqlite(Path(".coverage"), repo_root=Path("."))
cov_json = py_pytest_cov.to_coverage_json(report)
enaible_json = py_pytest_cov.to_enaible_json(report)
```

Combine parallel `.coverage.*` shards or check `fail_under` gates from the command line:

```bash
py-pytest-cov combine .coverage.worker1 .coverage.worker2 --json
py-pytest-cov check . --fail-under 85
```

## What py-pytest-cov Does

`py-pytest-cov` replaces brittle regex test-mapping heuristics and external `coverage` runtime dependencies with an in-process pure-Python 3.12+ library built exclusively on the standard library (`sqlite3`, `ast`, `tokenize`, `dis`, `tomllib`, `configparser`, `xml.etree.ElementTree`).

- **Zero-dependency `.coverage` SQLite v7 reader & shard combiner (`src/py_pytest_cov/sqlite_reader.py`):** Decodes `line_bits` bitmaps (`numbits_to_nums`) and `arc` branch tables, combines parallel `.coverage.*` shards across monorepo subpackages, and remaps CI/Docker paths via `[tool.coverage.paths]`.
- **Bytecode + AST statement, exclusion, and branch engine (`src/py_pytest_cov/ast_analyzer.py`):** Matches `coverage.py` v7.x executable statements, multiline statement mapping, `exclude_lines` / `exclude_also` block expansion, and branch arcs to `0.00 pp` differential parity.
- **Multi-format parsers & merger (`src/py_pytest_cov/parsers.py`):** Parses and merges `coverage.json`, `coverage-summary.json`, Cobertura `coverage.xml`, and `lcov.info`.
- **AST-accurate module graph & facade traversal (`src/py_pytest_cov/reachability.py`):** Resolves nested `*/src/` layouts, strips `src/` + `__init__.py` together, handles `from pkg import submod`, traverses `__init__.py` re-export facades transitively, detects `importlib`, `pytester`, and component-mirror harnesses, prevents cross-component stem false positives, and keeps strict epistemic separation between runtime `%` and static reachability.
- **CLI & Enaible schema (`src/py_pytest_cov/cli.py`, `formatters.py`):** Exposes `py-pytest-cov` (`python -m py_pytest_cov`) with `report`, `combine`, `check`, and `analyze` subcommands.

## Core Concepts

- **`CoverageConfig`:** Normalized configuration parsed from `.coveragerc`, `setup.cfg`, `tox.ini`, or `pyproject.toml` (`source`, `source_pkgs`, `omit`, `include`, `exclude_lines`, `exclude_also`, `fail_under`, `paths`).
- **`CoverageReport`:** Immutable analysis result carrying `mode` (`"runtime"`, `"hybrid"`, or `"static_reachability"`), per-file `FileCoverage` records, aggregate `CoverageSummary`, and `AnalysisDiagnostics`.
- **Strict Epistemic Separation:** `coverage_pct` is populated **only** for files measured by real runtime artifacts (`status="measured"`). Files outside an artifact's `source` scope remain `status="unmeasured"` (`coverage_pct=None`), and empty/docstring-only/pure re-export `__init__.py`/`.pyi` files are marked `status="non_executable"`.

## Go Deeper

- [docs/references/cli-and-api.md](docs/references/cli-and-api.md): Complete CLI reference, Python API signatures, and JSON output schemas.
- [docs/references/development-and-releases.md](docs/references/development-and-releases.md): Live `coverage.py` differential parity harness, 10-repo corpus verification, local quality gates (`checks/run.sh`), and PyPI release workflow.
- [CHANGELOG.md](CHANGELOG.md), [LICENSE](LICENSE), and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md): Release history, MIT license, and clean-room notices.
