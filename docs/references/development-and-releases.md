# Development, Parity Verification, and Releases

## Local Setup

```bash
uv sync
```

Runtime dependencies are strictly zero (`dependencies = []`). `coverage`, `pytest`, `mypy`, `ruff`, and `twine` live exclusively in `[dependency-groups] dev`.

## Quality Gates (`checks/run.sh`)

```bash
# Fast edit-tier checks (ruff, mypy --strict, hermetic + live synthetic coverage.py oracle tests)
./checks/run.sh --tier edit

# Commit-tier checks (full suite including 10-repo corpus parity, wheel/sdist build, twine check --strict, --no-deps smoke tests)
./checks/run.sh --tier commit

# CI-tier checks (full validation)
./checks/run.sh --tier ci
```

## Differential Parity Methodology

1. **Live `coverage.py` Oracle Parity (`tests/test_live_oracle.py`):**
   - Executes real `coverage run --branch` across synthetic Python suites (branches, multiline statements, docstrings, `pragma: no cover`, `if TYPE_CHECKING:`, parallel `.coverage.*` shards, `[tool.coverage.paths]` remapping, JSON/XML/LCOV exports) and compares `py-pytest-cov` against `coverage json` at **0.00 pp** tolerance.
   - Verifies **0.00 pp** statement and branch parity directly on real `.coverage` SQLite databases when present in local corpus repositories.
2. **10-Repo Corpus Structural Parity (`tests/test_corpus_parity.py`):**
   - Validates `httpx` facade traversal across all 18 `_*.py` modules, `fastapi` `applications.py` + `importlib` docs tests, `pytest` `src/`+`__init__.py` + `pytester` harness detection, `click` & `itsdangerous` facade/private imports, `airflow` nested `*/src/` resolution, `home-assistant/core` zero cross-component stem FPs, `raidar` `evaluation/` & `enaible-analyzers` `specs/` production role preservation, and `enaible-analyzers` root `.coverage` runtime mode.

## Releasing to PyPI

```bash
./checks/run.sh --tier ci
uv build
uv run twine check --strict dist/*
```
