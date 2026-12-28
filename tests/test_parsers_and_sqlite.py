"""Unit tests for SQLite numbits, JSON, Cobertura XML, LCOV parsers, and formatters."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from py_pytest_cov import (
    CoverageConfig,
    UnsafeXmlError,
    combine_coverage_sqlite,
    discover_coverage_artifacts,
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


def test_parse_coverage_sqlite_wraps_corrupt_and_legacy_v4_as_value_error(tmp_path: Path) -> None:
    corrupt = tmp_path / ".coverage.corrupt"
    corrupt.write_bytes(b"SQLite format 3\x00" + b"\xff" * 64)
    with pytest.raises(ValueError):
        parse_coverage_sqlite(corrupt, repo_root=tmp_path)

    legacy_v4 = tmp_path / ".coverage.v4"
    legacy_v4.write_text('!coverage.py: This is a private format{"lines":{}}', encoding="utf-8")
    with pytest.raises(ValueError):
        parse_coverage_sqlite(legacy_v4, repo_root=tmp_path)


def test_parse_coverage_sqlite_handles_special_uri_chars_and_rejects_symlink_sidecar(
    tmp_path: Path,
) -> None:
    # Directory containing `%`, `#`, and space (and `?` on POSIX; skip `?` on Windows)
    special_name = "dir%20#hash" if Path("C:/").anchor else "dir?q#hash%25"
    repo = tmp_path / special_name
    mod = repo / "pkg" / "mod.py"
    mod.parent.mkdir(parents=True)
    mod.write_text("x = 1\ny = 2\n", encoding="utf-8")

    db = repo / ".coverage"
    _create_synthetic_sqlite(db, {str(mod): [1]})
    rep = parse_coverage_sqlite(db, repo_root=repo)
    assert rep.summary.statements_total == 2
    assert rep.summary.statements_covered == 1

    # Symlinked -wal sidecar must be rejected
    outside = tmp_path / "outside.wal"
    outside.write_bytes(b"")
    wal_symlink = Path(f"{db}-wal")
    try:
        wal_symlink.symlink_to(outside)
    except OSError:
        return  # Windows without symlink privileges
    with pytest.raises(ValueError, match="symlinked sidecar"):
        parse_coverage_sqlite(db, repo_root=repo)


@pytest.mark.parametrize("payload", ["[]", '"hello"', "123", "null"])
def test_parse_coverage_json_rejects_non_dict_root(tmp_path: Path, payload: str) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(payload, encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        parse_coverage_json(bad, repo_root=tmp_path)


def test_parse_coverage_json_tolerates_utf8_bom(tmp_path: Path) -> None:
    bom_json = tmp_path / "bom.json"
    bom_json.write_bytes(
        b"\xef\xbb\xbf"
        + json.dumps(
            {
                "meta": {"format": 3, "branch_coverage": False},
                "files": {
                    "src/a.py": {
                        "executed_lines": [1, 2],
                        "missing_lines": [],
                        "summary": {"num_statements": 2, "covered_lines": 2},
                    }
                },
            }
        ).encode("utf-8")
    )
    rep = parse_coverage_json(bom_json, repo_root=tmp_path)
    assert rep.summary.statements_total == 2
    assert rep.summary.statements_covered == 2


def test_parse_coverage_sqlite_enforces_strict_repo_root_containment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    secret_src = outside_dir / "secret.py"
    secret_src.write_text("a = 1\nb = 2\nc = 3\nd = 4\n", encoding="utf-8")

    # Symlink inside repo pointing outside repo_root
    escape_link = repo / "escape.py"
    has_symlink = True
    try:
        escape_link.symlink_to(secret_src)
    except OSError:
        has_symlink = False

    # Also test CWD fallback isolation: put a file matching relative name in CWD outside repo_root
    cwd_dir = tmp_path / "cwd_trap"
    cwd_dir.mkdir()
    (cwd_dir / "trap.py").write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
    monkeypatch.chdir(cwd_dir)

    db = repo / ".coverage"
    entries: dict[str, list[int]] = {
        str(secret_src): [1],
        "trap.py": [1],
    }
    if has_symlink:
        entries[str(escape_link)] = [1]
    _create_synthetic_sqlite(db, entries)

    rep = parse_coverage_sqlite(db, repo_root=repo)
    fmap = rep.file_map()
    # None of the external, symlink-escaped, or CWD-trap files may be read from disk!
    for f in fmap.values():
        assert f.classification_reason == "source_missing_fallback"
        assert f.statements_total == 1  # Only executed line count from DB, not 3/4 lines from disk!


def test_discover_coverage_artifacts_skips_symlinks_and_outside_data_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    # Valid external artifacts that symlinks / data_file try to pull in
    ext_db = outside / ".coverage"
    _create_synthetic_sqlite(ext_db, {str(outside / "a.py"): [1]})
    ext_json = outside / "coverage.json"
    ext_json.write_text('{"files": {}}', encoding="utf-8")

    # Valid internal artifact
    in_json = repo / "coverage.json"
    in_json.write_text('{"files": {}}', encoding="utf-8")

    try:
        (repo / ".coverage").symlink_to(ext_db)
        (repo / "sub").symlink_to(outside, target_is_directory=True)
    except OSError:
        return  # Windows without symlink privileges

    cfg = CoverageConfig(config_root=repo, data_file="../outside/.coverage")
    found = discover_coverage_artifacts(repo, config=cfg)
    assert found == [in_json.resolve()]


def test_discover_coverage_artifacts_finds_deep_monorepo_and_warns_when_pruned(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "monorepo"
    deep_api = repo / "services" / "domain" / "payments" / "api"
    deep_api.mkdir(parents=True)
    deep_json = deep_api / "coverage.json"
    deep_json.write_text(
        json.dumps(
            {
                "meta": {"format": 3, "branch_coverage": False},
                "files": {
                    "services/domain/payments/api/app.py": {
                        "executed_lines": [1, 2],
                        "missing_lines": [],
                        "summary": {"num_statements": 2, "covered_lines": 2},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (deep_api / "app.py").write_text("x = 1\ny = 2\n", encoding="utf-8")

    # Default max_depth=None discovers deep monorepo artifacts cleanly with no warnings
    default_warnings: list[str] = []
    found_all = discover_coverage_artifacts(repo, warnings=default_warnings)
    assert found_all == [deep_json.resolve()]
    assert default_warnings == []

    # Explicit max_depth=2 prunes deeper dirs and emits a clear diagnostic warning
    pruned_warnings: list[str] = []
    found_pruned = discover_coverage_artifacts(repo, max_depth=2, warnings=pruned_warnings)
    assert found_pruned == []
    assert any("max_depth=2" in w and "pruned" in w for w in pruned_warnings)

    with pytest.raises(ValueError, match="max_depth"):
        discover_coverage_artifacts(repo, max_depth=-1)




