"""Live differential parity tests against real upstream coverage.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import coverage
import pytest

from py_pytest_cov import (
    CoverageConfig,
    combine_coverage_sqlite,
    load_coverage_config,
    parse_cobertura_xml,
    parse_coverage_json,
    parse_coverage_sqlite,
    parse_lcov,
    to_coverage_json,
)

ENAIBLE_REPO = Path("/Users/adamjackson/Projects/work/enaible-analyzers")
CLICK_REPO = Path(
    "/Users/adamjackson/Projects/work/enaible-analyzers/.repo-test-suite/public-corpus/python/click"
)

_SYNTHETIC_MODULE = '''\
"""Synthetic module exercising coverage.py statements, exclusions, and branches."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import os

CONST = (
    1
    + 2
    + 3
)

GLOBAL_COUNTER = 0


@dataclass
class Box:
    """Dataclass with bare and defaulted annotations."""

    label: str
    value: int = 0


def classify(n: int) -> str:
    """Branching function with pragma exclusion."""
    global GLOBAL_COUNTER
    GLOBAL_COUNTER += 1
    if n < 0:
        return "neg"
    elif n == 0:  # pragma: no cover
        return "zero"
    elif n < 10:
        return "small"
    else:
        return "large"


def loop_sum(items: list[int]) -> int:
    total = 0
    for item in items:
        if item > 0:
            total += item
    return total


def while_true_stop(limit: int) -> int:
    i = 0
    while True:
        if i >= limit:
            return i
        i += 1


def with_and_try(path: str | None) -> int:
    try:
        if path is None:
            return -1
        with open(path, encoding="utf-8") as fh:
            data = fh.read()
        return len(data)
    except OSError:
        return -2
    finally:
        flag = True
        if flag:
            _ = 1


def stub_func() -> None:
    ...


def matcher(code: int) -> str:
    match code:
        case 200:
            return "ok"
        case 404:
            return "missing"
        case _:
            return "other"


if __name__ == "__main__":  # pragma: no cover
    print(classify(1))
'''


def _assert_exact_file_parity(
    oracle_file: dict[str, object],
    ours_file: dict[str, object],
    *,
    check_branches: bool,
) -> None:
    assert ours_file["executed_lines"] == oracle_file["executed_lines"]
    assert ours_file["missing_lines"] == oracle_file["missing_lines"]
    assert ours_file["summary"]["num_statements"] == oracle_file["summary"]["num_statements"]  # type: ignore[index]
    assert ours_file["summary"]["covered_lines"] == oracle_file["summary"]["covered_lines"]  # type: ignore[index]
    assert (
        abs(
            float(ours_file["summary"]["percent_statements_covered"])  # type: ignore[index]
            - float(oracle_file["summary"]["percent_statements_covered"])  # type: ignore[index]
        )
        < 1e-9
    )
    if check_branches:
        assert ours_file["summary"]["num_branches"] == oracle_file["summary"]["num_branches"]  # type: ignore[index]
        assert (
            ours_file["summary"]["covered_branches"] == oracle_file["summary"]["covered_branches"]  # type: ignore[index]
        )
        assert (
            ours_file["summary"]["num_partial_branches"]  # type: ignore[index]
            == oracle_file["summary"]["num_partial_branches"]  # type: ignore[index]
        )
        assert (
            abs(
                float(ours_file["summary"]["percent_covered"])  # type: ignore[index]
                - float(oracle_file["summary"]["percent_covered"])  # type: ignore[index]
            )
            < 1e-9
        )


@pytest.mark.oracle
@pytest.mark.parametrize("branch", [False, True])
def test_live_coverage_py_synthetic_line_and_branch_parity(
    tmp_path: Path, branch: bool
) -> None:
    """Run real coverage.py (line + branch) and assert 0.00 pp parity."""
    src_dir = tmp_path / "src" / "sample"
    src_dir.mkdir(parents=True)
    mod_path = src_dir / "engine.py"
    mod_path.write_text(_SYNTHETIC_MODULE, encoding="utf-8")

    data_file = tmp_path / "sample.txt"
    data_file.write_text("hello", encoding="utf-8")

    runner = tmp_path / "run_tests.py"
    runner.write_text(
        f"import sys\n"
        f"sys.path.insert(0, {str(tmp_path / 'src')!r})\n"
        f"from sample import engine\n"
        f"engine.classify(-5)\n"
        f"engine.classify(5)\n"
        f"engine.loop_sum([1, -2, 3])\n"
        f"engine.while_true_stop(2)\n"
        f"engine.with_and_try({str(data_file)!r})\n"
        f"engine.with_and_try(None)\n"
        f"engine.matcher(200)\n",
        encoding="utf-8",
    )

    cov_db = tmp_path / ".coverage"
    cmd = [sys.executable, "-m", "coverage", "run", "--data-file", str(cov_db)]
    if branch:
        cmd.append("--branch")
    cmd.extend(["--source", str(src_dir), str(runner)])
    subprocess.run(cmd, cwd=tmp_path, check=True)

    # Generate real coverage.py JSON, Cobertura XML, and LCOV exports
    oracle_json = tmp_path / "oracle.json"
    oracle_xml = tmp_path / "oracle.xml"
    oracle_lcov = tmp_path / "oracle.info"
    subprocess.run(
        [sys.executable, "-m", "coverage", "json", "--data-file", str(cov_db), "-o", str(oracle_json)],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(
        [sys.executable, "-m", "coverage", "xml", "--data-file", str(cov_db), "-o", str(oracle_xml)],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(
        [sys.executable, "-m", "coverage", "lcov", "--data-file", str(cov_db), "-o", str(oracle_lcov)],
        cwd=tmp_path,
        check=True,
    )

    oracle_data = json.loads(oracle_json.read_text(encoding="utf-8"))

    # 1. SQLite direct reader parity (0.00 pp!)
    ours_sqlite = parse_coverage_sqlite(cov_db, repo_root=tmp_path, apply_filters=False)
    ours_json = to_coverage_json(ours_sqlite)
    oracle_files_norm = {k.replace("\\", "/"): v for k, v in oracle_data["files"].items()}
    assert set(ours_json["files"].keys()) == set(oracle_files_norm.keys())
    for k in oracle_files_norm:
        _assert_exact_file_parity(oracle_files_norm[k], ours_json["files"][k], check_branches=branch)

    # 2. coverage.json parser parity
    ours_from_json = parse_coverage_json(oracle_json, repo_root=tmp_path)
    assert abs(
        (ours_from_json.summary.coverage_pct or 0.0) - float(oracle_data["totals"]["percent_covered"])
    ) < 1e-9

    # 3. Cobertura XML parser parity on statement counts
    ours_from_xml = parse_cobertura_xml(oracle_xml, repo_root=tmp_path)
    assert ours_from_xml.summary.statements_total == oracle_data["totals"]["num_statements"]
    assert ours_from_xml.summary.statements_covered == oracle_data["totals"]["covered_lines"]

    # 4. LCOV parser parity on statement counts
    ours_from_lcov = parse_lcov(oracle_lcov, repo_root=tmp_path)
    assert ours_from_lcov.summary.statements_total == oracle_data["totals"]["num_statements"]
    assert ours_from_lcov.summary.statements_covered == oracle_data["totals"]["covered_lines"]


@pytest.mark.oracle
def test_live_coverage_py_parallel_shards_and_paths_remapping(tmp_path: Path) -> None:
    """Run real `coverage run --parallel-mode --branch` across 2 shards and verify 0.00 pp combine parity."""
    src_dir = tmp_path / "src" / "pkg"
    src_dir.mkdir(parents=True)
    mod_path = src_dir / "math_ops.py"
    mod_path.write_text(
        "def sign(x: int) -> int:\n"
        "    if x > 0:\n"
        "        return 1\n"
        "    if x < 0:\n"
        "        return -1\n"
        "    return 0\n",
        encoding="utf-8",
    )

    t1 = tmp_path / "t1.py"
    t1.write_text(
        f"import sys; sys.path.insert(0, {str(tmp_path / 'src')!r})\n"
        "from pkg.math_ops import sign\n"
        "assert sign(5) == 1\n",
        encoding="utf-8",
    )
    t2 = tmp_path / "t2.py"
    t2.write_text(
        f"import sys; sys.path.insert(0, {str(tmp_path / 'src')!r})\n"
        "from pkg.math_ops import sign\n"
        "assert sign(-5) == -1 and sign(0) == 0\n",
        encoding="utf-8",
    )

    for script in (t1, t2):
        subprocess.run(
            [
                sys.executable,
                "-m",
                "coverage",
                "run",
                "--parallel-mode",
                "--branch",
                "--source",
                str(src_dir),
                str(script),
            ],
            cwd=tmp_path,
            check=True,
        )

    shards = sorted(tmp_path.glob(".coverage.*"))
    assert len(shards) == 2

    # Combine with py-pytest-cov BEFORE coverage.py deletes the shards on combine
    ours_combined = combine_coverage_sqlite(shards, repo_root=tmp_path, apply_filters=False)
    ours_json = to_coverage_json(ours_combined)

    # Now combine with real coverage.py and compare
    subprocess.run([sys.executable, "-m", "coverage", "combine"], cwd=tmp_path, check=True)
    oracle_json = tmp_path / "combined_oracle.json"
    subprocess.run(
        [sys.executable, "-m", "coverage", "json", "-o", str(oracle_json)],
        cwd=tmp_path,
        check=True,
    )
    oracle_data = json.loads(oracle_json.read_text(encoding="utf-8"))

    assert ours_json["totals"]["num_statements"] == oracle_data["totals"]["num_statements"]
    assert ours_json["totals"]["covered_lines"] == oracle_data["totals"]["covered_lines"]
    assert ours_json["totals"]["num_branches"] == oracle_data["totals"]["num_branches"]
    assert ours_json["totals"]["covered_branches"] == oracle_data["totals"]["covered_branches"]
    assert abs(ours_json["totals"]["percent_covered"] - oracle_data["totals"]["percent_covered"]) < 1e-9


@pytest.mark.oracle
@pytest.mark.corpus
@pytest.mark.skipif(
    not (ENAIBLE_REPO / ".coverage").is_file(),
    reason="Local enaible-analyzers/.coverage oracle not present",
)
def test_live_oracle_enaible_analyzers_real_sqlite_exact_parity(tmp_path: Path) -> None:
    """Assert 0.00 pp exact parity across ALL 170 files in real enaible-analyzers/.coverage."""
    old_cwd = Path.cwd()
    try:
        os.chdir(ENAIBLE_REPO)

        # 1. With enaible-analyzers/.coveragerc
        out_rc = tmp_path / "enaible_rc.json"
        cov_rc = coverage.Coverage(
            data_file=str(ENAIBLE_REPO / ".coverage"),
            config_file=str(ENAIBLE_REPO / ".coveragerc"),
        )
        cov_rc.load()
        cov_rc.json_report(outfile=str(out_rc))
        oracle_rc = json.loads(out_rc.read_text(encoding="utf-8"))

        ours_rc = parse_coverage_sqlite(ENAIBLE_REPO / ".coverage", repo_root=ENAIBLE_REPO)
        ours_rc_json = to_coverage_json(ours_rc)
        assert set(ours_rc_json["files"].keys()) == set(oracle_rc["files"].keys())
        for k in oracle_rc["files"]:
            _assert_exact_file_parity(oracle_rc["files"][k], ours_rc_json["files"][k], check_branches=True)

        # 2. All 170 files (no rcfile, ignore_errors=True for deleted files)
        out_all = tmp_path / "enaible_all.json"
        cov_all = coverage.Coverage(
            data_file=str(ENAIBLE_REPO / ".coverage"),
            config_file=False,
        )
        cov_all.load()
        cov_all.json_report(outfile=str(out_all), ignore_errors=True)
        oracle_all = json.loads(out_all.read_text(encoding="utf-8"))

        ours_all = parse_coverage_sqlite(
            ENAIBLE_REPO / ".coverage",
            config=CoverageConfig(config_root=ENAIBLE_REPO, ignore_errors=True),
            repo_root=ENAIBLE_REPO,
            apply_filters=False,
        )
        ours_all_json = to_coverage_json(ours_all)
        assert len(ours_all_json["files"]) == len(oracle_all["files"])
        assert ours_all_json["totals"]["num_statements"] == oracle_all["totals"]["num_statements"]
        assert ours_all_json["totals"]["covered_lines"] == oracle_all["totals"]["covered_lines"]
        assert ours_all_json["totals"]["num_branches"] == oracle_all["totals"]["num_branches"]
        assert ours_all_json["totals"]["covered_branches"] == oracle_all["totals"]["covered_branches"]
        assert (
            abs(
                ours_all_json["totals"]["percent_covered"]
                - oracle_all["totals"]["percent_covered"]
            )
            < 1e-9
        )
    finally:
        os.chdir(old_cwd)


@pytest.mark.oracle
@pytest.mark.corpus
@pytest.mark.skipif(
    not (CLICK_REPO / "src" / "click").is_dir(),
    reason="Local click corpus repo not present",
)
def test_live_oracle_fresh_coverage_run_on_real_corpus_repo(tmp_path: Path) -> None:
    """Run live `coverage run --branch -m pytest` on real upstream `click` tests and assert 0.00 pp parity."""
    cov_db = tmp_path / ".coverage"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(CLICK_REPO / "src")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "run",
            "--branch",
            "--data-file",
            str(cov_db),
            "--source",
            str(CLICK_REPO / "src" / "click"),
            "-m",
            "pytest",
            "-q",
            str(CLICK_REPO / "tests" / "test_arguments.py"),
            str(CLICK_REPO / "tests" / "test_parser.py"),
        ],
        cwd=CLICK_REPO,
        env=env,
        check=True,
    )
    oracle_json = tmp_path / "click_oracle.json"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "json",
            "--data-file",
            str(cov_db),
            "-o",
            str(oracle_json),
        ],
        cwd=CLICK_REPO,
        check=True,
    )
    oracle_data = json.loads(oracle_json.read_text(encoding="utf-8"))
    ours = parse_coverage_sqlite(
        cov_db,
        config=load_coverage_config(CLICK_REPO),
        repo_root=CLICK_REPO,
        apply_filters=False,
    )
    ours_json = to_coverage_json(ours)

    assert len(oracle_data["files"]) >= 10
    assert ours_json["totals"]["num_statements"] == oracle_data["totals"]["num_statements"]
    assert ours_json["totals"]["covered_lines"] == oracle_data["totals"]["covered_lines"]
    assert ours_json["totals"]["num_branches"] == oracle_data["totals"]["num_branches"]
    assert ours_json["totals"]["covered_branches"] == oracle_data["totals"]["covered_branches"]
    assert (
        abs(ours_json["totals"]["percent_covered"] - oracle_data["totals"]["percent_covered"])
        < 1e-9
    )
