"""Unit tests for coverage.py configuration loading and path remapping."""

from __future__ import annotations

from pathlib import Path

from py_pytest_cov.config import (
    file_matches_config_filters,
    is_in_source_scope,
    load_coverage_config,
    remap_path_with_config,
)
from py_pytest_cov.models import DEFAULT_EXCLUDE_LINES, CoverageConfig


def test_load_pyproject_toml_config(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.coverage.run]
branch = true
source = ["src/mypkg"]
omit = ["tests/*", "*/migrations/*"]

[tool.coverage.report]
fail_under = 92.5
precision = 2
show_missing = true
exclude_also = [
    "raise NotImplementedError",
    "if __name__ == .__main__.:",
]

[tool.coverage.paths]
source = [
    "src/mypkg",
    "*/site-packages/mypkg",
    "/github/workspace/src/mypkg",
]
""",
        encoding="utf-8",
    )

    cfg = load_coverage_config(tmp_path)
    assert cfg.config_path == (tmp_path / "pyproject.toml").resolve()
    assert cfg.branch is True
    assert cfg.source == ("src/mypkg",)
    assert cfg.omit == ("tests/*", "*/migrations/*")
    assert cfg.fail_under == 92.5
    assert cfg.precision == 2
    assert cfg.show_missing is True
    for pat in DEFAULT_EXCLUDE_LINES:
        assert pat in cfg.exclude_lines
    assert "raise NotImplementedError" in cfg.exclude_lines
    assert "source" in cfg.paths
    assert len(cfg.paths["source"]) == 3


def test_load_coveragerc_takes_precedence_over_pyproject(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.coverage.report]\nfail_under = 50\n",
        encoding="utf-8",
    )
    (tmp_path / ".coveragerc").write_text(
        """
[run]
source = src/app
omit =
    src/app/vendor/*
    tests/*

[report]
fail_under = 85
exclude_lines =
    pragma: no cover
    raise AssertionError
""",
        encoding="utf-8",
    )

    cfg = load_coverage_config(tmp_path)
    assert cfg.config_path == (tmp_path / ".coveragerc").resolve()
    assert cfg.fail_under == 85.0
    assert cfg.source == ("src/app",)
    assert cfg.exclude_lines == ("pragma: no cover", "raise AssertionError")


def test_load_setup_cfg_and_tox_ini(tmp_path: Path) -> None:
    (tmp_path / "setup.cfg").write_text(
        """
[coverage:run]
branch = True
source = pkg_a, pkg_b

[coverage:report]
fail_under = 80
""",
        encoding="utf-8",
    )
    cfg = load_coverage_config(tmp_path)
    assert cfg.config_path == (tmp_path / "setup.cfg").resolve()
    assert cfg.branch is True
    assert cfg.source == ("pkg_a", "pkg_b")
    assert cfg.fail_under == 80.0


def test_paths_remapping_and_ci_prefix_stripping(tmp_path: Path) -> None:
    src_file = tmp_path / "src" / "mypkg" / "core.py"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("x = 1\n", encoding="utf-8")

    cfg = CoverageConfig(
        config_root=tmp_path,
        paths={
            "source": (
                "src/mypkg",
                "*/site-packages/mypkg",
                "/github/workspace/src/mypkg",
            )
        },
    )

    assert (
        remap_path_with_config(
            "/opt/venv/lib/python3.12/site-packages/mypkg/core.py", cfg, tmp_path
        )
        == "src/mypkg/core.py"
    )
    assert (
        remap_path_with_config("/github/workspace/src/mypkg/core.py", cfg, tmp_path)
        == "src/mypkg/core.py"
    )
    # Unconfigured Docker prefix still strips cleanly when target file exists
    assert (
        remap_path_with_config("/app/work/src/mypkg/core.py", CoverageConfig(config_root=tmp_path), tmp_path)
        == "src/mypkg/core.py"
    )


def test_include_omit_and_source_scope(tmp_path: Path) -> None:
    cfg = CoverageConfig(
        config_root=tmp_path,
        source=("src/app",),
        run_omit=("src/app/legacy/*",),
        report_include=("src/app/core/*",),
    )

    assert file_matches_config_filters("src/app/core/engine.py", None, cfg, repo_root=tmp_path)
    assert not file_matches_config_filters("src/app/cli.py", None, cfg, repo_root=tmp_path)
    assert not file_matches_config_filters("src/app/legacy/old.py", None, cfg, repo_root=tmp_path)

    assert is_in_source_scope("src/app/core/engine.py", cfg, tmp_path)
    assert not is_in_source_scope("scripts/deploy.py", cfg, tmp_path)


def test_windows_drive_remapping_and_dotdot_normalization(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    src_file = repo / "src" / "mypkg" / "core.py"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("x = 1\n", encoding="utf-8")

    # Outside file that must NEVER be matched via `..` traversal
    outside = tmp_path / "secret.py"
    outside.write_text("SECRET = 1\n", encoding="utf-8")

    cfg = CoverageConfig(config_root=repo)
    assert (
        remap_path_with_config(r"C:\Users\runner\work\repo\src\mypkg\core.py", cfg, repo)
        == "src/mypkg/core.py"
    )
    assert (
        remap_path_with_config(r"D:\src\mypkg\..\mypkg\core.py", cfg, repo)
        == "src/mypkg/core.py"
    )
    assert (
        remap_path_with_config("/github/workspace/a/../src/mypkg/core.py", cfg, repo)
        == "src/mypkg/core.py"
    )
    # Traversal attempt outside repo must not map onto outside file
    remapped_escape = remap_path_with_config("/app/../../secret.py", cfg, repo)
    assert remapped_escape != "secret.py"


def test_load_coverage_config_rejects_symlink_and_relative_escape(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside_cfg = tmp_path / "outside.coveragerc"
    outside_cfg.write_text("[report]\nfail_under = 99\n", encoding="utf-8")

    symlink_rc = repo / ".coveragerc"
    try:
        symlink_rc.symlink_to(outside_cfg)
    except OSError:
        return  # Windows without symlink privileges

    # Auto-discovered symlink escaping repo_root must be ignored
    cfg = load_coverage_config(repo)
    assert cfg.config_path is None
    assert cfg.fail_under is None

    # Explicit relative config_file escaping repo_root must raise ValueError
    try:
        load_coverage_config(repo, config_file="../outside.coveragerc")
    except ValueError:
        pass
    else:
        raise AssertionError("Expected ValueError for escaping relative config_file")


def test_load_coverage_config_tolerates_non_utf8_and_malformed_values(tmp_path: Path) -> None:
    # Non-UTF-8 .coveragerc and setup.cfg should fall back cleanly to valid pyproject.toml
    (tmp_path / ".coveragerc").write_bytes(b"\xff\xfe[run]\ninvalid\x80\x81\n")
    (tmp_path / "setup.cfg").write_bytes(b"\xff\xfe[coverage:run]\n")
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.coverage.run]
branch = true

[tool.coverage.report]
fail_under = true
precision = "not-an-int"
""",
        encoding="utf-8",
    )

    cfg = load_coverage_config(tmp_path)
    assert cfg.config_path == (tmp_path / "pyproject.toml").resolve()
    assert cfg.branch is True
    assert cfg.fail_under is None
    assert cfg.precision == 0


