"""Opt-in runtime coverage collection runner (never invoked unless explicitly enabled)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .config import load_coverage_config
from .models import CoverageConfig, CoverageReport
from .parsers import (
    merge_reports,
    parse_cobertura_xml,
    parse_coverage_json,
    parse_lcov,
)
from .sqlite_reader import combine_coverage_sqlite

DEFAULT_RUNNER_TIMEOUT_SECONDS: float = 300.0
_PROBE_TIMEOUT_SECONDS: float = 10.0


@dataclass(frozen=True)
class CoverageCollectionResult:
    """Outcome of an opt-in runtime coverage collection run."""

    report: CoverageReport | None
    command: tuple[str, ...] = ()
    returncode: int | None = None
    warnings: tuple[str, ...] = ()
    timed_out: bool = False
    runner_kind: str = ""


def _is_sqlite_file(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open("rb") as fh:
            return fh.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _probe_python_modules(
    python_exe: Path | str,
    modules: Sequence[str],
    *,
    warnings: list[str] | None = None,
) -> bool:
    """Check whether ``python_exe`` can import all specified modules without mutating state."""
    imports = "; ".join(f"import {m}" for m in modules)
    try:
        proc = subprocess.run(
            [str(python_exe), "-c", imports],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
        return proc.returncode == 0
    except subprocess.TimeoutExpired:
        if warnings is not None:
            warnings.append(
                f"Coverage runner probe timed out after {_PROBE_TIMEOUT_SECONDS}s "
                f"for interpreter '{python_exe}' (checking {', '.join(modules)})."
            )
        return False
    except (OSError, subprocess.SubprocessError):
        return False


def _find_repo_venv_python(repo_root: Path) -> Path | None:
    """Locate a repository-local virtualenv Python executable strictly inside ``repo_root``."""
    root_resolved = repo_root.resolve()
    candidates = (
        root_resolved / ".venv" / "bin" / "python",
        root_resolved / "venv" / "bin" / "python",
        root_resolved / ".venv" / "Scripts" / "python.exe",
        root_resolved / "venv" / "Scripts" / "python.exe",
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _build_coverage_run_args(
    data_file: Path,
    pytest_cache: Path,
    config: CoverageConfig | None,
) -> list[str]:
    args = ["run", "--data-file", str(data_file)]
    if config is not None and config.branch:
        args.append("--branch")
    args.extend(["-m", "pytest", "-o", f"cache_dir={pytest_cache}"])
    return args


def _build_pytest_cov_args(
    repo_root: Path,
    pytest_cache: Path,
    config: CoverageConfig | None,
) -> list[str]:
    args = ["-m", "pytest", "-o", f"cache_dir={pytest_cache}"]
    if config is not None and config.source:
        for src in config.source:
            args.append(f"--cov={src}")
    elif (repo_root / "src").is_dir():
        args.append("--cov=src")
    else:
        args.append("--cov=.")
    if config is not None and config.branch:
        args.append("--cov-branch")
    args.append("--cov-report=")
    return args


def detect_python_coverage_command(
    repo_root: Path,
    *,
    data_file: Path,
    pytest_cache: Path,
    config: CoverageConfig | None = None,
    warnings: list[str] | None = None,
) -> tuple[tuple[str, ...], str]:
    """Detect an available Python test+coverage command without installing dependencies.

    Detection order:
    1. Repo-local virtualenv (``.venv`` / ``venv``) with ``coverage`` + ``pytest`` (or ``pytest-cov``).
    2. ``uv run --no-sync`` when ``uv`` is on PATH and a repo-local ``.venv`` already exists.
    3. Active Python interpreter (``sys.executable``) with ``coverage`` + ``pytest`` (or ``pytest-cov``).
    """
    cov_args = _build_coverage_run_args(data_file, pytest_cache, config)
    pcov_args = _build_pytest_cov_args(repo_root, pytest_cache, config)

    # 1. Repo-local virtualenv
    venv_py = _find_repo_venv_python(repo_root)
    if venv_py is not None:
        if _probe_python_modules(venv_py, ("coverage", "pytest"), warnings=warnings):
            return (str(venv_py), "-m", "coverage", *cov_args), "venv_coverage"
        if _probe_python_modules(venv_py, ("pytest", "pytest_cov"), warnings=warnings):
            return (str(venv_py), *pcov_args), "venv_pytest_cov"

    # 2. `uv run --no-sync` ONLY when a repo-local `.venv` already exists
    # (never let `uv` create a new `.venv` directory inside a clean target repo).
    uv_bin = shutil.which("uv")
    if (
        uv_bin is not None
        and (repo_root / ".venv").is_dir()
        and ((repo_root / "uv.lock").is_file() or (repo_root / "pyproject.toml").is_file())
    ):
        try:
            probe = subprocess.run(
                [uv_bin, "run", "--no-sync", "python", "-c", "import coverage, pytest"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                timeout=_PROBE_TIMEOUT_SECONDS,
                check=False,
            )
            if probe.returncode == 0:
                return (
                    uv_bin,
                    "run",
                    "--no-sync",
                    "python",
                    "-m",
                    "coverage",
                    *cov_args,
                ), "uv_coverage"
        except subprocess.TimeoutExpired:
            if warnings is not None:
                warnings.append(
                    f"Coverage runner probe timed out after {_PROBE_TIMEOUT_SECONDS}s "
                    "for 'uv run --no-sync'."
                )
        except (OSError, subprocess.SubprocessError):
            pass

    # 3. Active Python interpreter (`sys.executable`)
    if _probe_python_modules(sys.executable, ("coverage", "pytest"), warnings=warnings):
        return (sys.executable, "-m", "coverage", *cov_args), "sys_coverage"
    if _probe_python_modules(sys.executable, ("pytest", "pytest_cov"), warnings=warnings):
        return (sys.executable, *pcov_args), "sys_pytest_cov"

    return (), "missing"


def _parse_temp_artifacts(
    tmp_dir: Path,
    *,
    repo_root: Path,
    config: CoverageConfig,
    apply_config_filters: bool,
) -> tuple[CoverageReport | None, list[str]]:
    """Parse any coverage artifacts emitted into the temporary directory."""
    warnings: list[str] = []
    sqlite_paths: list[Path] = []
    other_reports: list[CoverageReport] = []

    for child in sorted(tmp_dir.iterdir()):
        if not child.is_file() or child.is_symlink():
            continue
        name = child.name
        if (name == ".coverage" or name.startswith(".coverage.")) and _is_sqlite_file(child):
            sqlite_paths.append(child)
        elif name.endswith(".json"):
            try:
                other_reports.append(
                    parse_coverage_json(child, repo_root=repo_root, config=config)
                )
            except Exception as exc:
                warnings.append(f"Failed to parse collected JSON coverage '{name}': {exc}")
        elif name.endswith(".xml"):
            try:
                other_reports.append(
                    parse_cobertura_xml(child, repo_root=repo_root, config=config)
                )
            except Exception as exc:
                warnings.append(f"Failed to parse collected XML coverage '{name}': {exc}")
        elif name.endswith(".info"):
            try:
                other_reports.append(parse_lcov(child, repo_root=repo_root, config=config))
            except Exception as exc:
                warnings.append(f"Failed to parse collected LCOV coverage '{name}': {exc}")

    reports: list[CoverageReport] = []
    if sqlite_paths:
        try:
            reports.append(
                combine_coverage_sqlite(
                    sqlite_paths,
                    config=config,
                    repo_root=repo_root,
                    apply_filters=apply_config_filters,
                )
            )
        except Exception as exc:
            warnings.append(f"Failed to parse collected SQLite coverage: {exc}")
    reports.extend(other_reports)

    if not reports:
        return None, warnings
    return merge_reports(reports), warnings


def collect_coverage(
    repo_root: Path | str,
    *,
    config: CoverageConfig | None = None,
    config_file: Path | str | None = None,
    timeout_seconds: float = DEFAULT_RUNNER_TIMEOUT_SECONDS,
    command: Sequence[str] | None = None,
    apply_config_filters: bool = True,
    allow_test_failures: bool = False,
) -> CoverageCollectionResult:
    """Run the repository's Python test suite with coverage into a temporary directory.

    This helper is strictly opt-in and never leaves coverage databases, pytest caches,
    or bytecode artifacts inside ``repo_root``. Fails closed (``report=None``) with
    structured warnings if the runner is missing, times out, fails, or produces no
    coverage data.

    Args:
        repo_root: Target Python repository root directory.
        config: Optional preloaded ``CoverageConfig``.
        config_file: Optional explicit coverage config file path.
        timeout_seconds: Maximum wall-clock seconds before terminating the runner.
        command: Optional explicit argv sequence overriding auto-detection (executed
            with ``shell=False``). Supports ``{data_file}`` and ``{tmp_dir}`` tokens.
        apply_config_filters: Whether to apply config ``include``/``omit`` filters.
        allow_test_failures: When ``False`` (default), any non-zero exit code fails
            closed with ``report=None``.
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be > 0")

    root = Path(repo_root).resolve()
    if not root.is_dir():
        return CoverageCollectionResult(
            report=None,
            warnings=(f"Repository root does not exist or is not a directory: {root}",),
            runner_kind="missing",
        )

    eff_config = (
        config
        if config is not None
        else load_coverage_config(root, config_file=config_file)
    )

    with tempfile.TemporaryDirectory(prefix="py-pytest-cov-run-") as tmp_str:
        tmp_dir = Path(tmp_str)
        data_file = tmp_dir / ".coverage"
        pytest_cache = tmp_dir / "pytest_cache"

        probe_warnings: list[str] = []
        if command is not None:
            if not command or any(not isinstance(arg, str) or not arg for arg in command):
                return CoverageCollectionResult(
                    report=None,
                    warnings=("Custom coverage runner command must be a non-empty sequence of strings",),
                    runner_kind="custom",
                )
            cmd = tuple(
                arg.replace("{data_file}", str(data_file)).replace("{tmp_dir}", str(tmp_dir))
                for arg in command
            )
            runner_kind = "custom"
        else:
            cmd, runner_kind = detect_python_coverage_command(
                root,
                data_file=data_file,
                pytest_cache=pytest_cache,
                config=eff_config,
                warnings=probe_warnings,
            )
            if not cmd:
                return CoverageCollectionResult(
                    report=None,
                    command=(),
                    returncode=None,
                    warnings=(
                        *probe_warnings,
                        "Opt-in coverage collection could not find a Python coverage runner "
                        "(checked repo venv, uv --no-sync, and active Python coverage/pytest).",
                    ),
                    runner_kind="missing",
                )

        # Configure clean environment: route coverage data to temp dir and avoid __pycache__ writes
        env = dict(os.environ)
        env["COVERAGE_FILE"] = str(data_file)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        src_dir = root / "src"
        if src_dir.is_dir():
            existing_pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = (
                f"{src_dir}{os.pathsep}{existing_pp}" if existing_pp else str(src_dir)
            )

        warnings: list[str] = list(probe_warnings)
        try:
            proc = subprocess.run(
                list(cmd),
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return CoverageCollectionResult(
                report=None,
                command=cmd,
                returncode=None,
                warnings=(
                    *warnings,
                    f"Opt-in coverage runner timed out after {timeout_seconds}s: {' '.join(cmd)}",
                ),
                timed_out=True,
                runner_kind=runner_kind,
            )
        except OSError as exc:
            return CoverageCollectionResult(
                report=None,
                command=cmd,
                returncode=None,
                warnings=(
                    *warnings,
                    f"Opt-in coverage runner failed to start ({exc}): {' '.join(cmd)}",
                ),
                runner_kind=runner_kind,
            )

        if proc.returncode != 0:
            detail_raw = (proc.stderr or proc.stdout or "").strip().splitlines()
            tail = detail_raw[-1][:200] if detail_raw else ""
            msg = f"Opt-in coverage runner exited with code {proc.returncode}"
            if tail:
                msg += f": {tail}"
            warnings.append(msg)
            if not allow_test_failures:
                return CoverageCollectionResult(
                    report=None,
                    command=cmd,
                    returncode=proc.returncode,
                    warnings=tuple(warnings),
                    runner_kind=runner_kind,
                )

        parsed_report, parse_warnings = _parse_temp_artifacts(
            tmp_dir,
            repo_root=root,
            config=eff_config,
            apply_config_filters=apply_config_filters,
        )
        warnings.extend(parse_warnings)

        if parsed_report is None:
            warnings.append(
                "Opt-in coverage runner completed without emitting coverage artifacts into temp dir."
            )
            return CoverageCollectionResult(
                report=None,
                command=cmd,
                returncode=proc.returncode,
                warnings=tuple(warnings),
                runner_kind=runner_kind,
            )

        # Replace transient temp paths with a deterministic virtual marker so callers
        # do not receive deleted temporary paths in report.artifacts.
        clean_report = CoverageReport(
            mode=parsed_report.mode,
            files=parsed_report.files,
            summary=parsed_report.summary,
            repo_root=parsed_report.repo_root,
            artifacts=(f"<collected:{runner_kind}>",),
            config=parsed_report.config,
            format_source=parsed_report.format_source,
            coverage_version=parsed_report.coverage_version,
            diagnostics=parsed_report.diagnostics,
        )
        return CoverageCollectionResult(
            report=clean_report,
            command=cmd,
            returncode=proc.returncode,
            warnings=tuple(warnings),
            runner_kind=runner_kind,
        )
