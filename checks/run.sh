#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

TIER="edit"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --tier)
      TIER="${2:-edit}"
      shift 2
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

echo "[py-pytest-cov] Running ruff check (tier=${TIER})..."
uv run ruff check src tests

echo "[py-pytest-cov] Running mypy --strict (tier=${TIER})..."
uv run mypy --strict src tests

echo "[py-pytest-cov] Running pytest suite (tier=${TIER})..."
if [[ "${TIER}" == "edit" ]]; then
  uv run pytest -m "not corpus" -q
elif [[ "${TIER}" == "commit" || "${TIER}" == "ci" ]]; then
  uv run pytest -v

  echo "[py-pytest-cov] Building pure-Python wheel + sdist and checking PyPI metadata..."
  TMP_DIST="$(mktemp -d)"
  TMP_VENV_WHL="$(mktemp -d)"
  TMP_VENV_SDIST="$(mktemp -d)"
  trap 'rm -rf "${TMP_DIST}" "${TMP_VENV_WHL}" "${TMP_VENV_SDIST}"' EXIT

  uv build --out-dir "${TMP_DIST}"
  uv run twine check --strict "${TMP_DIST}"/*

  echo "[py-pytest-cov] Verifying wheel and sdist archive contents..."
  TMP_DIST="${TMP_DIST}" uv run python - <<'PY'
import os
import tarfile
import zipfile
from pathlib import Path

dist_dir = Path(os.environ["TMP_DIST"])
whl = next(dist_dir.glob("py_pytest_cov-*.whl"))
with zipfile.ZipFile(whl) as zf:
    names = set(zf.namelist())
    assert "py_pytest_cov/py.typed" in names, "Missing py.typed in wheel"
    assert any(n.endswith("licenses/LICENSE") for n in names), "Missing LICENSE in wheel"
    assert any(n.endswith("licenses/THIRD_PARTY_NOTICES.md") for n in names), "Missing THIRD_PARTY_NOTICES.md in wheel"
    assert not any("HANDOFF.md" in n for n in names), "HANDOFF.md leaked into wheel"

sdist = next(dist_dir.glob("py_pytest_cov-*.tar.gz"))
with tarfile.open(sdist, "r:gz") as tf:
    names = tf.getnames()
    assert any(n.endswith("/LICENSE") for n in names), "Missing LICENSE in sdist"
    assert any(n.endswith("/THIRD_PARTY_NOTICES.md") for n in names), "Missing THIRD_PARTY_NOTICES.md in sdist"
    assert any(n.endswith("/README.md") for n in names), "Missing README.md in sdist"
    assert any(n.endswith("/CHANGELOG.md") for n in names), "Missing CHANGELOG.md in sdist"
    assert not any("HANDOFF.md" in n for n in names), "HANDOFF.md leaked into sdist"
print("Archive verification passed:", whl.name, sdist.name)
PY

  WHEEL_PATH="$(ls "${TMP_DIST}"/py_pytest_cov-*.whl | head -n 1)"
  SDIST_PATH="$(ls "${TMP_DIST}"/py_pytest_cov-*.tar.gz | head -n 1)"

  echo "[py-pytest-cov] Running isolated --no-deps wheel + CLI smoke test..."
  uv venv --no-project "${TMP_VENV_WHL}" >/dev/null 2>&1
  uv pip install --python "${TMP_VENV_WHL}/bin/python" --no-deps "${WHEEL_PATH}" >/dev/null
  "${TMP_VENV_WHL}/bin/py-pytest-cov" --version
  "${TMP_VENV_WHL}/bin/python" - <<'PY'
import sqlite3
import tempfile
from pathlib import Path
import py_pytest_cov

with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    pkg = root / "src" / "demo"
    pkg.mkdir(parents=True)
    mod = pkg / "calc.py"
    mod.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    db = root / ".coverage"
    con = sqlite3.connect(db)
    con.executescript(
        "CREATE TABLE coverage_schema (version integer);"
        "CREATE TABLE meta (key text, value text, unique(key));"
        "CREATE TABLE file (id integer primary key, path text, unique(path));"
        "CREATE TABLE context (id integer primary key, context text, unique(context));"
        "CREATE TABLE line_bits (file_id integer, context_id integer, numbits blob);"
    )
    con.execute("INSERT INTO coverage_schema VALUES (7)")
    con.execute("INSERT INTO meta VALUES ('has_arcs', '0')")
    con.execute("INSERT INTO file VALUES (1, ?)", (str(mod),))
    con.execute("INSERT INTO context VALUES (1, '')")
    con.execute("INSERT INTO line_bits VALUES (1, 1, ?)", (py_pytest_cov.nums_to_numbits([1, 2]),))
    con.commit()
    con.close()

    rep = py_pytest_cov.analyze_repository(root)
    assert rep.mode == "runtime", rep.mode
    assert rep.summary.coverage_pct == 100.0, rep.summary
    enaible = py_pytest_cov.to_enaible_json(rep)
    assert enaible["tool"] == "py-pytest-cov"
    assert enaible["summary"]["statements_covered"] == 2

print(f"Zero-dep wheel smoke passed: py-pytest-cov v{py_pytest_cov.__version__}")
PY

  echo "[py-pytest-cov] Running isolated --no-deps sdist build + CLI smoke test..."
  uv venv --no-project "${TMP_VENV_SDIST}" >/dev/null 2>&1
  uv pip install --python "${TMP_VENV_SDIST}/bin/python" --no-deps "${SDIST_PATH}" >/dev/null
  "${TMP_VENV_SDIST}/bin/py-pytest-cov" --version
else
  echo "Unknown tier: ${TIER} (expected edit|commit|ci)" >&2
  exit 2
fi

echo "[py-pytest-cov] All checks passed (tier=${TIER})."
