"""Unit tests for SQLite numbits, JSON, Cobertura XML, LCOV parsers, and formatters."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from py_pytest_cov import (
    UnsafeXmlError,
    combine_coverage_sqlite,
    format_text_report,
    merge_reports,
    numbits_to_nums,
    nums_to_numbits,
    parse_cobertura_xml,
    parse_coverage_json,
    parse_coverage_sqlite,
    parse_lcov,
    to_coverage_json,
    to_enaible_json,
)


def _create_synthetic_sqlite(
    db_path: Path,
    file_lines: dict[str, list[int]],
    *,
    arcs: dict[str, list[tuple[int, int]]] | None = None,
) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE coverage_schema (version integer);
        CREATE TABLE meta (key text, value text, unique (key));
        CREATE TABLE file (id integer primary key, path text, unique (path));
        CREATE TABLE context (id integer primary key, context text, unique (context));
        CREATE TABLE line_bits (file_id integer, context_id integer, numbits blob);
        CREATE TABLE arc (file_id integer, context_id integer, fromno integer, tono integer);
        """
    )
    conn.execute("INSERT INTO coverage_schema VALUES (7)")
    conn.execute("INSERT INTO meta VALUES ('version', '7.13.1')")
    conn.execute("INSERT INTO meta VALUES ('has_arcs', ?)", ("1" if arcs else "0",))
    conn.execute("INSERT INTO context VALUES (1, 'test_unit')")

    for idx, (fpath, lines) in enumerate(file_lines.items(), start=1):
        conn.execute("INSERT INTO file VALUES (?, ?)", (idx, fpath))
        if arcs is None:
            conn.execute(
                "INSERT INTO line_bits VALUES (?, 1, ?)",
                (idx, nums_to_numbits(lines)),
            )
        else:
            for fromno, tono in arcs.get(fpath, []):
                conn.execute(
                    "INSERT INTO arc VALUES (?, 1, ?, ?)",
                    (idx, fromno, tono),
                )
    conn.commit()
    conn.close()


def test_numbits_roundtrip() -> None:
    expected = {1, 2, 7, 8, 9, 15, 16, 42, 127, 128, 513}
    blob = nums_to_numbits(expected)
    assert numbits_to_nums(blob) == expected
    assert numbits_to_nums(b"") == set()
    assert nums_to_numbits([]) == b""


def test_sqlite_line_mode_and_shard_combine(tmp_path: Path) -> None:
    mod = tmp_path / "pkg" / "calc.py"
    mod.parent.mkdir(parents=True)
    mod.write_text(
        "def f(x: int) -> int:\n"
        "    if x > 0:\n"
        "        return x\n"
        "    return -x\n",
        encoding="utf-8",
    )

    shard1 = tmp_path / ".coverage.worker1"
    shard2 = tmp_path / ".coverage.worker2"
    _create_synthetic_sqlite(shard1, {str(mod): [1, 2, 3]})
    _create_synthetic_sqlite(shard2, {str(mod): [1, 2, 4]})

    r1 = parse_coverage_sqlite(shard1, repo_root=tmp_path)
    assert r1.summary.statements_total == 4
    assert r1.summary.statements_covered == 3
    assert r1.files[0].missing_lines == (4,)

    combined = combine_coverage_sqlite([shard1, shard2], repo_root=tmp_path)
    assert combined.summary.statements_total == 4
    assert combined.summary.statements_covered == 4
    assert combined.summary.coverage_pct == 100.0
    assert combined.files[0].contexts == ("test_unit",)

    text = format_text_report(combined, show_missing=True)
    assert "pkg/calc.py" in text
    assert "100%" in text


def test_parse_coverage_json_and_summary(tmp_path: Path) -> None:
    cov_json = tmp_path / "coverage.json"
    cov_json.write_text(
        json.dumps(
            {
                "meta": {"format": 3, "version": "7.13.1", "branch_coverage": True},
                "files": {
                    "src/a.py": {
                        "executed_lines": [1, 2, 3],
                        "missing_lines": [4],
                        "excluded_lines": [5],
                        "executed_branches": [[2, 3]],
                        "missing_branches": [[2, 4]],
                        "summary": {
                            "num_statements": 4,
                            "covered_lines": 3,
                            "num_branches": 2,
                            "covered_branches": 1,
                            "num_partial_branches": 1,
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    rep = parse_coverage_json(cov_json, repo_root=tmp_path)
    assert rep.summary.statements_total == 4
    assert rep.summary.statements_covered == 3
    assert rep.summary.branches_total == 2
    assert rep.summary.branches_covered == 1
    assert rep.summary.partial_branches == 1

    roundtrip = to_coverage_json(rep)
    assert roundtrip["totals"]["covered_lines"] == 3
    assert roundtrip["totals"]["num_branches"] == 2

    enaible = to_enaible_json(rep)
    assert enaible["tool"] == "py-pytest-cov"
    assert enaible["language"] == "python"
    assert enaible["summary"]["statements_covered"] == 3


def test_parse_cobertura_xml_and_lcov_and_merge(tmp_path: Path) -> None:
    xml_path = tmp_path / "coverage.xml"
    xml_path.write_text(
        """<?xml version="1.0" ?>
<coverage version="7.13.1">
  <sources><source>src</source></sources>
  <packages>
    <package name="pkg">
      <classes>
        <class name="mod.py" filename="pkg/mod.py">
          <lines>
            <line number="1" hits="1"/>
            <line number="2" hits="1" branch="true" condition-coverage="50% (1/2)"/>
            <line number="3" hits="1"/>
            <line number="4" hits="0"/>
          </lines>
        </class>
      </classes>
    </package>
  </packages>
</coverage>
""",
        encoding="utf-8",
    )
    lcov_path = tmp_path / "lcov.info"
    lcov_path.write_text(
        "SF:pkg/mod.py\n"
        "DA:1,1\n"
        "DA:2,1\n"
        "DA:3,0\n"
        "DA:4,1\n"
        "BRDA:2,0,0,1\n"
        "BRDA:2,0,1,1\n"
        "end_of_record\n",
        encoding="utf-8",
    )

    rep_xml = parse_cobertura_xml(xml_path, repo_root=tmp_path)
    assert rep_xml.summary.statements_total == 4
    assert rep_xml.summary.statements_covered == 3
    assert rep_xml.summary.branches_total == 2
    assert rep_xml.summary.branches_covered == 1

    rep_lcov = parse_lcov(lcov_path, repo_root=tmp_path)
    assert rep_lcov.summary.statements_covered == 3
    assert rep_lcov.summary.branches_covered == 2

    merged = merge_reports([rep_xml, rep_lcov])
    assert merged.summary.statements_total == 4
    assert merged.summary.statements_covered == 4
    assert merged.summary.statement_coverage_pct == 100.0


def test_parse_coverage_json_rejects_booleans_and_non_positive_lines(tmp_path: Path) -> None:
    cov_json = tmp_path / "malformed.json"
    cov_json.write_text(
        json.dumps(
            {
                "meta": {"format": 3, "branch_coverage": True},
                "files": {
                    "src/a.py": {
                        "executed_lines": [5, True, False, 0, -2, "7", 5],
                        "missing_lines": [6, True, 0, -1],
                        "excluded_lines": [10, False, 0, -4],
                        "executed_branches": [[5, 6], [True, 6], [5, False], [0, 6], [5, 0], [5, -1]],
                        "missing_branches": [[6, 7], [False, 7], [-2, 7]],
                        "summary": {
                            "num_statements": True,
                            "covered_lines": False,
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    rep = parse_coverage_json(cov_json, repo_root=tmp_path)
    assert len(rep.files) == 1
    f = rep.files[0]
    assert f.executed_lines == (5,)
    assert f.missing_lines == (6,)
    assert f.excluded_lines == (10,)
    assert f.executed_branches == ((5, -1), (5, 6))
    assert f.missing_branches == ((6, 7),)
    assert f.statements_total == 2
    assert f.statements_covered == 1
    assert f.branches_total == 3
    assert f.branches_covered == 2


@pytest.mark.parametrize(
    ("payload", "encoding"),
    [
        ('<?xml version="1.0"?><!DOCTYPE coverage [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><coverage/>', "utf-8"),
        ('<?xml version="1.0"?><!doctype coverage><coverage/>', "utf-8"),
        ('<?xml version="1.0"?><!ENTITY foo "bar"><coverage/>', "utf-8"),
        ('<?xml version="1.0"?><!DOCTYPE coverage><coverage/>', "utf-16"),
    ],
)
def test_parse_cobertura_xml_rejects_doctype_and_entity(
    tmp_path: Path, payload: str, encoding: str
) -> None:
    xml_path = tmp_path / "unsafe.xml"
    xml_path.write_bytes(payload.encode(encoding))
    with pytest.raises(UnsafeXmlError) as exc_info:
        parse_cobertura_xml(xml_path, repo_root=tmp_path)
    assert isinstance(exc_info.value, ValueError)


def test_parse_cobertura_xml_resolves_relative_sources_against_repo_root_not_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    src_file = repo / "src" / "pkg" / "mod.py"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("x = 1\ny = 2\n", encoding="utf-8")

    xml_path = repo / "coverage.xml"
    xml_path.write_text(
        """<?xml version="1.0" ?>
<coverage version="7.13.1">
  <sources><source>src</source></sources>
  <packages>
    <package name="pkg">
      <classes>
        <class name="mod.py" filename="pkg/mod.py">
          <lines>
            <line number="1" hits="1"/>
            <line number="2" hits="0"/>
          </lines>
        </class>
      </classes>
    </package>
  </packages>
</coverage>
""",
        encoding="utf-8",
    )

    monkeypatch.chdir(other_cwd)
    assert Path.cwd().resolve() == other_cwd.resolve()

    rep = parse_cobertura_xml(xml_path, repo_root=repo)
    assert [f.path for f in rep.files] == ["src/pkg/mod.py"]
    assert rep.files[0].executed_lines == (1,)
    assert rep.files[0].missing_lines == (2,)

