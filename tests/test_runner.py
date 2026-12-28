"""Tests for opt-in runtime coverage collection runner (default-off, clean temp dir, fail-closed)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from py_pytest_cov import (
    analyze_repository,
    collect_coverage,
    detect_python_coverage_command,
)
from py_pytest_cov.cli import main


def _make_sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "sample_repo"
    (repo / "src" / "calc").mkdir(parents=True)
    (repo / "src" / "calc" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "calc" / "ops.py").write_text(
        "def classify(x: int) -> str:\n"
        "    if x > 0:\n"
        "        return 'pos'\n"
        "    return 'nonpos'\n",
        encoding="utf-8",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_ops.py").write_text(
        "from calc.ops import classify\n"
        "def test_pos() -> None:\n"
        "    assert classify(5) == 'pos'\n",
        encoding="utf-8",
    )
    (repo / "pyproject.toml").write_text(
        "[tool.coverage.run]\n"
        "source = ['src/calc']\n"
        "branch = true\n",
        encoding="utf-8",
    )
    return repo


def _snapshot_tree(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*")}


def test_default_off_never_invokes_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_sample_repo(tmp_path)

    def _boom(*args: object, **kwargs: object) -> object:
        raise AssertionError("collect_coverage must not run when run_tests=False")

    monkeypatch.setattr("py_pytest_cov.analyzer.collect_coverage", _boom)

    rep = analyze_repository(repo)
    assert rep.mode == "static_reachability"
    assert rep.summary.coverage_pct is None
    assert rep.summary.files_measured == 0


def test_existing_artifact_skips_runner_even_when_opted_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_sample_repo(tmp_path)
    (repo / "coverage.json").write_text(
        json.dumps(
            {
                "meta": {"format": 3, "branch_coverage": False},
                "files": {
                    "src/calc/ops.py": {
                        "executed_lines": [1, 2, 3],
                        "missing_lines": [4],
                        "summary": {"num_statements": 4, "covered_lines": 3},
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    def _boom(*args: object, **kwargs: object) -> object:
        raise AssertionError("collect_coverage must not run when an artifact already exists")

    monkeypatch.setattr("py_pytest_cov.analyzer.collect_coverage", _boom)

    rep = analyze_repository(repo, run_tests=True)
    assert rep.summary.files_measured == 1
    assert rep.summary.coverage_pct == 75.0


def test_opt_in_live_collection_measures_and_leaves_repo_clean(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    before = _snapshot_tree(repo)

    rep = analyze_repository(repo, run_tests=True, timeout_seconds=60.0)
    after = _snapshot_tree(repo)

    # Zero untracked artifacts (.coverage, .pytest_cache, __pycache__) left in target repo!
    assert after == before
    assert rep.mode in {"runtime", "hybrid"}
    assert rep.summary.files_measured >= 1
    assert rep.summary.coverage_pct is not None
    f = rep.file_map()["src/calc/ops.py"]
    assert f.status == "measured"
    assert f.statements_total == 4
    assert f.statements_covered == 3
    assert f.missing_lines == (4,)
    assert f.branches_total == 2
    assert f.branches_covered == 1
    assert rep.artifacts == ("<collected:sys_coverage>",) or any(
        a.startswith("<collected:") for a in rep.artifacts
    )


def test_custom_command_emitting_json_into_tmp_dir(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    before = _snapshot_tree(repo)

    script = (
        "import json, pathlib, sys; "
        "out = pathlib.Path(sys.argv[1]) / 'coverage.json'; "
        "out.write_text(json.dumps({'meta': {'format': 3, 'branch_coverage': False}, "
        "'files': {'src/calc/ops.py': {'executed_lines': [1, 2, 3, 4], 'missing_lines': [], "
        "'summary': {'num_statements': 4, 'covered_lines': 4}}}}), encoding='utf-8')"
    )
    rep = analyze_repository(
        repo,
        run_tests=True,
        runner_command=[sys.executable, "-c", script, "{tmp_dir}"],
    )
    assert _snapshot_tree(repo) == before
    assert rep.summary.coverage_pct == 100.0
    assert rep.artifacts == ("<collected:custom>",)


def test_fail_closed_on_missing_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_sample_repo(tmp_path)
    monkeypatch.setattr(
        "py_pytest_cov.runner.detect_python_coverage_command",
        lambda *args, **kwargs: ((), "missing"),
    )

    rep = analyze_repository(repo, run_tests=True)
    assert rep.mode == "static_reachability"
    assert rep.summary.coverage_pct is None
    assert any("could not find a Python coverage runner" in w for w in rep.diagnostics.warnings)


def test_fail_closed_on_timeout(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    res = collect_coverage(
        repo,
        timeout_seconds=0.2,
        command=[sys.executable, "-c", "import time; time.sleep(5)"],
    )
    assert res.report is None
    assert res.timed_out is True
    assert any("timed out" in w for w in res.warnings)

    rep = analyze_repository(
        repo,
        run_tests=True,
        timeout_seconds=0.2,
        runner_command=[sys.executable, "-c", "import time; time.sleep(5)"],
    )
    assert rep.mode == "static_reachability"
    assert rep.summary.coverage_pct is None
    assert any("timed out" in w for w in rep.diagnostics.warnings)


def test_fail_closed_on_failing_tests_missing_executable_and_empty_output(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)

    # 1. Failing command (non-zero exit)
    res_fail = collect_coverage(repo, command=[sys.executable, "-c", "import sys; sys.exit(1)"])
    assert res_fail.report is None
    assert res_fail.returncode == 1
    assert any("exited with code 1" in w for w in res_fail.warnings)

    # 2. Missing executable
    res_missing = collect_coverage(repo, command=["nonexistent_py_pytest_cov_runner_xyz_999"])
    assert res_missing.report is None
    assert any("failed to start" in w for w in res_missing.warnings)

    # 3. Exit 0 but no coverage artifact emitted
    res_empty = collect_coverage(repo, command=[sys.executable, "-c", "pass"])
    assert res_empty.report is None
    assert res_empty.returncode == 0
    assert any("without emitting coverage artifacts" in w for w in res_empty.warnings)

    # 4. Invalid timeout
    with pytest.raises(ValueError, match="timeout_seconds"):
        collect_coverage(repo, timeout_seconds=0)


def test_cli_analyze_opt_in_run_tests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _make_sample_repo(tmp_path)
    before = _snapshot_tree(repo)

    rc = main(["analyze", str(repo), "--run-tests", "--timeout", "60", "--json"])
    assert rc == 0
    assert _snapshot_tree(repo) == before
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["files_measured"] >= 1
    assert data["summary"]["coverage_pct"] is not None


def test_probe_timeout_records_diagnostic_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_sample_repo(tmp_path)

    def _always_timeout(*args: object, **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(cmd=["python", "-c", "import coverage"], timeout=10.0)

    monkeypatch.setattr("py_pytest_cov.runner.subprocess.run", _always_timeout)

    probe_warnings: list[str] = []
    cmd, kind = detect_python_coverage_command(
        repo,
        data_file=tmp_path / ".coverage",
        pytest_cache=tmp_path / "cache",
        warnings=probe_warnings,
    )
    assert cmd == ()
    assert kind == "missing"
    assert any("probe timed out" in w for w in probe_warnings)

    rep = analyze_repository(repo, run_tests=True)
    assert rep.mode == "static_reachability"
    assert rep.summary.coverage_pct is None
    assert any("probe timed out" in w for w in rep.diagnostics.warnings)

