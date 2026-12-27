"""CLI end-to-end tests for py-pytest-cov."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from py_pytest_cov.cli import main


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert "py-pytest-cov" in capsys.readouterr().out


def test_cli_analyze_and_check_thresholds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "src" / "demo").mkdir(parents=True)
    (tmp_path / "src" / "demo" / "mod.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_mod.py").write_text(
        "from demo.mod import add\ndef test_add() -> None:\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )

    # Static analyze (no runtime artifact)
    rc = main(["analyze", str(tmp_path), "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["tool"] == "py-pytest-cov"
    assert data["mode"] == "static_reachability"
    assert data["summary"]["coverage_pct"] is None
    assert data["summary"]["reached_production_files"] == 1

    # Add runtime coverage.json artifact
    (tmp_path / "coverage.json").write_text(
        json.dumps(
            {
                "meta": {"format": 3, "version": "7.13.1", "branch_coverage": False},
                "files": {
                    "src/demo/mod.py": {
                        "executed_lines": [1, 2],
                        "missing_lines": [],
                        "excluded_lines": [],
                        "summary": {"num_statements": 2, "covered_lines": 2},
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    rc = main(["report", str(tmp_path / "coverage.json"), "--repo-root", str(tmp_path), "--json"])
    assert rc == 0
    cov_out = json.loads(capsys.readouterr().out)
    assert cov_out["totals"]["percent_covered"] == 100.0

    # check pass vs fail
    assert main(["check", str(tmp_path), "--fail-under", "90"]) == 0
    capsys.readouterr()
    assert main(["check", str(tmp_path), "--fail-under", "101"]) == 1
    capsys.readouterr()

    # missing artifact returns 2
    assert main(["report", str(tmp_path / "does_not_exist.coverage")]) == 2
