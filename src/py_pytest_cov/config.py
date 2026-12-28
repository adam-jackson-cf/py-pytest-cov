"""Configuration loader for pyproject.toml, .coveragerc, setup.cfg, and tox.ini."""

from __future__ import annotations

import configparser
import fnmatch
import os
import posixpath
import re
import tomllib
from pathlib import Path
from typing import Any

from .models import (
    DEFAULT_EXCLUDE_LINES,
    DEFAULT_PARTIAL_ALWAYS,
    DEFAULT_PARTIAL_BRANCHES,
    CoverageConfig,
)


def _parse_ini_list(raw: str | None) -> tuple[str, ...]:
    """Parse multiline or comma-separated coverage.py INI list value."""
    if not raw:
        return ()
    items: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # coverage.py splits single-line comma lists for file patterns, but regex lists
        # (exclude_lines) are strictly line-separated; this helper is for file lists.
        if "\n" not in raw and "," in stripped:
            for part in stripped.split(","):
                p = part.strip()
                if p:
                    items.append(p)
        else:
            items.append(stripped)
    return tuple(items)


def _parse_ini_regex_list(raw: str | None) -> tuple[str, ...]:
    """Parse newline-separated regex list from INI config."""
    if not raw:
        return ()
    items: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped:
            items.append(stripped)
    return tuple(items)


def _parse_toml_str_list(val: Any) -> tuple[str, ...]:
    if val is None:
        return ()
    if isinstance(val, str):
        return (val.strip(),) if val.strip() else ()
    if isinstance(val, list):
        return tuple(str(x).strip() for x in val if str(x).strip())
    return ()


def _parse_ini_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_ini_float(raw: str | None) -> float | None:
    if raw is None or not raw.strip():
        return None
    try:
        return float(raw.strip())
    except ValueError:
        return None


def _parse_ini_int(raw: str | None, default: int = 0) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _parse_toml_int(val: Any, default: int = 0) -> int:
    if type(val) is int:
        return val
    if isinstance(val, str):
        try:
            return int(val.strip())
        except ValueError:
            return default
    return default


def _parse_toml_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        try:
            return float(val.strip())
        except ValueError:
            return None
    return None


def _load_toml_config(path: Path) -> CoverageConfig | None:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError):
        return None

    tool = data.get("tool")
    if not isinstance(tool, dict):
        return None
    cov = tool.get("coverage")
    if not isinstance(cov, dict) or not cov:
        return None

    run_raw = cov.get("run")
    run: dict[str, Any] = run_raw if isinstance(run_raw, dict) else {}
    report_raw = cov.get("report")
    report: dict[str, Any] = report_raw if isinstance(report_raw, dict) else {}
    paths_obj = cov.get("paths")
    paths_raw: dict[str, Any] = paths_obj if isinstance(paths_obj, dict) else {}

    source = _parse_toml_str_list(run.get("source"))
    source_pkgs = _parse_toml_str_list(run.get("source_pkgs"))
    run_omit = _parse_toml_str_list(run.get("omit"))
    run_include = _parse_toml_str_list(run.get("include"))
    report_omit = _parse_toml_str_list(report.get("omit"))
    report_include = _parse_toml_str_list(report.get("include"))

    if "exclude_lines" in report:
        exclude_lines = _parse_toml_str_list(report.get("exclude_lines"))
    else:
        exclude_lines = DEFAULT_EXCLUDE_LINES
    exclude_also = _parse_toml_str_list(report.get("exclude_also"))
    if exclude_also:
        exclude_lines = (*exclude_lines, *exclude_also)

    if "partial_branches" in report:
        partial_branches = _parse_toml_str_list(report.get("partial_branches"))
    else:
        partial_branches = DEFAULT_PARTIAL_BRANCHES
    partial_also = _parse_toml_str_list(report.get("partial_also"))
    if partial_also:
        partial_branches = (*partial_branches, *partial_also)

    paths: dict[str, tuple[str, ...]] = {}
    for k, v in paths_raw.items():
        vals = _parse_toml_str_list(v)
        if vals:
            paths[str(k)] = vals

    fail_under = _parse_toml_float(report.get("fail_under"))

    return CoverageConfig(
        config_path=path.resolve(),
        config_root=path.resolve().parent,
        source=source,
        source_pkgs=source_pkgs,
        omit=tuple(dict.fromkeys((*run_omit, *report_omit))),
        include=tuple(dict.fromkeys((*run_include, *report_include))),
        run_omit=run_omit,
        run_include=run_include,
        report_omit=report_omit,
        report_include=report_include,
        branch=bool(run.get("branch", False)),
        relative_files=bool(run.get("relative_files", False)),
        data_file=str(run.get("data_file", ".coverage")),
        parallel=bool(run.get("parallel", False)),
        exclude_lines=exclude_lines,
        partial_branches=partial_branches,
        partial_always=DEFAULT_PARTIAL_ALWAYS,
        fail_under=fail_under,
        precision=_parse_toml_int(report.get("precision"), 0),
        show_missing=bool(report.get("show_missing", False)),
        skip_covered=bool(report.get("skip_covered", False)),
        skip_empty=bool(report.get("skip_empty", False)),
        ignore_errors=bool(report.get("ignore_errors", False)),
        paths=paths,
    )


def _load_ini_config(path: Path, *, prefix: str) -> CoverageConfig | None:
    parser = configparser.RawConfigParser()
    try:
        text = path.read_text(encoding="utf-8")
        parser.read_string(text)
    except (OSError, UnicodeDecodeError, configparser.Error, ValueError):
        return None

    run_sec = f"{prefix}run"
    report_sec = f"{prefix}report"
    paths_sec = f"{prefix}paths"

    if not any(parser.has_section(s) for s in (run_sec, report_sec, paths_sec)):
        return None

    def get_opt(sec: str, opt: str) -> str | None:
        if parser.has_option(sec, opt):
            return parser.get(sec, opt)
        return None

    source = _parse_ini_list(get_opt(run_sec, "source"))
    source_pkgs = _parse_ini_list(get_opt(run_sec, "source_pkgs"))
    run_omit = _parse_ini_list(get_opt(run_sec, "omit"))
    run_include = _parse_ini_list(get_opt(run_sec, "include"))
    report_omit = _parse_ini_list(get_opt(report_sec, "omit"))
    report_include = _parse_ini_list(get_opt(report_sec, "include"))

    if parser.has_option(report_sec, "exclude_lines"):
        exclude_lines = _parse_ini_regex_list(get_opt(report_sec, "exclude_lines"))
    else:
        exclude_lines = DEFAULT_EXCLUDE_LINES
    exclude_also = _parse_ini_regex_list(get_opt(report_sec, "exclude_also"))
    if exclude_also:
        exclude_lines = (*exclude_lines, *exclude_also)

    if parser.has_option(report_sec, "partial_branches"):
        partial_branches = _parse_ini_regex_list(get_opt(report_sec, "partial_branches"))
    else:
        partial_branches = DEFAULT_PARTIAL_BRANCHES
    partial_also = _parse_ini_regex_list(get_opt(report_sec, "partial_also"))
    if partial_also:
        partial_branches = (*partial_branches, *partial_also)

    paths: dict[str, tuple[str, ...]] = {}
    if parser.has_section(paths_sec):
        for k, v in parser.items(paths_sec):
            vals = _parse_ini_regex_list(v)
            if vals:
                paths[k] = vals

    return CoverageConfig(
        config_path=path.resolve(),
        config_root=path.resolve().parent,
        source=source,
        source_pkgs=source_pkgs,
        omit=tuple(dict.fromkeys((*run_omit, *report_omit))),
        include=tuple(dict.fromkeys((*run_include, *report_include))),
        run_omit=run_omit,
        run_include=run_include,
        report_omit=report_omit,
        report_include=report_include,
        branch=_parse_ini_bool(get_opt(run_sec, "branch"), False),
        relative_files=_parse_ini_bool(get_opt(run_sec, "relative_files"), False),
        data_file=(get_opt(run_sec, "data_file") or ".coverage").strip(),
        parallel=_parse_ini_bool(get_opt(run_sec, "parallel"), False),
        exclude_lines=exclude_lines,
        partial_branches=partial_branches,
        partial_always=DEFAULT_PARTIAL_ALWAYS,
        fail_under=_parse_ini_float(get_opt(report_sec, "fail_under")),
        precision=_parse_ini_int(get_opt(report_sec, "precision"), 0),
        show_missing=_parse_ini_bool(get_opt(report_sec, "show_missing"), False),
        skip_covered=_parse_ini_bool(get_opt(report_sec, "skip_covered"), False),
        skip_empty=_parse_ini_bool(get_opt(report_sec, "skip_empty"), False),
        ignore_errors=_parse_ini_bool(get_opt(report_sec, "ignore_errors"), False),
        paths=paths,
    )


_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:/(.*)$")


def _contained_config_file(candidate: Path, root: Path) -> Path | None:
    """Return resolved config path iff it exists and stays strictly within root."""
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_file() or not resolved.is_relative_to(root):
        return None
    return resolved


def load_coverage_config(
    repo_root: Path | str,
    *,
    config_file: Path | str | None = None,
) -> CoverageConfig:
    """Load coverage.py configuration following coverage.py's discovery order.

    Discovery order:
    1. Explicit ``config_file`` if provided.
    2. ``.coveragerc``
    3. ``setup.cfg`` (sections ``coverage:run``, ``coverage:report``, ``coverage:paths``)
    4. ``tox.ini`` (sections ``coverage:run``, ``coverage:report``, ``coverage:paths``)
    5. ``pyproject.toml`` (``[tool.coverage.*]``)
    """
    root = Path(repo_root).resolve()

    if config_file is not None:
        cfg_input = Path(config_file)
        if not cfg_input.is_absolute():
            cfg_path = (root / cfg_input).resolve()
            if not cfg_path.is_relative_to(root):
                raise ValueError(
                    f"Relative coverage config path escapes repo_root: '{config_file}'"
                )
        else:
            cfg_path = cfg_input.resolve()
        if cfg_path.suffix == ".toml":
            loaded = _load_toml_config(cfg_path)
            return loaded if loaded is not None else CoverageConfig(config_path=cfg_path, config_root=cfg_path.parent)
        prefix = "coverage:" if cfg_path.name in {"setup.cfg", "tox.ini"} else ""
        loaded = _load_ini_config(cfg_path, prefix=prefix)
        return loaded if loaded is not None else CoverageConfig(config_path=cfg_path, config_root=cfg_path.parent)

    candidates: list[tuple[Path, str]] = [
        (root / ".coveragerc", "ini:"),
        (root / "setup.cfg", "ini:coverage:"),
        (root / "tox.ini", "ini:coverage:"),
        (root / "pyproject.toml", "toml"),
    ]
    for candidate, kind in candidates:
        safe_candidate = _contained_config_file(candidate, root)
        if safe_candidate is None:
            continue
        if kind == "toml":
            loaded = _load_toml_config(safe_candidate)
        else:
            loaded = _load_ini_config(safe_candidate, prefix=kind.removeprefix("ini:"))
        if loaded is not None:
            return loaded

    return CoverageConfig(config_root=root)


def _normalize_absolute_like(norm: str) -> tuple[str, bool]:
    """Normalize `..` segments on POSIX or Windows drive paths and report if absolute-like."""
    drive_match = _WINDOWS_DRIVE_RE.match(norm)
    if drive_match is not None:
        drive_prefix = norm[:2]
        tail_norm = posixpath.normpath("/" + drive_match.group(1))
        return f"{drive_prefix}{tail_norm}", True
    if norm.startswith("/"):
        return posixpath.normpath(norm), True
    return norm, False


def remap_path_with_config(
    raw_path: str,
    config: CoverageConfig | None,
    repo_root: Path | None,
) -> str:
    """Apply [tool.coverage.paths] equivalence rules and normalize to POSIX path.

    In coverage.py, the first entry in each `[paths]` list is the local canonical
    prefix, and subsequent entries are alternate prefixes (possibly containing `*`
    wildcards such as `*/site-packages` or `/github/workspace/*`) mapped onto it.
    """
    norm, _ = _normalize_absolute_like(raw_path.replace("\\", "/"))
    root = repo_root.resolve() if repo_root is not None else (config.config_root if config else None)

    if config and config.paths:
        for group in config.paths.values():
            if len(group) < 2:
                continue
            canonical_prefix = group[0].replace("\\", "/").rstrip("/")
            for alt in group[1:]:
                alt_norm = alt.replace("\\", "/").rstrip("/")
                matched_suffix = _match_path_prefix(norm, alt_norm)
                if matched_suffix is not None:
                    candidate = (
                        f"{canonical_prefix}/{matched_suffix}"
                        if canonical_prefix and matched_suffix
                        else (canonical_prefix or matched_suffix)
                    )
                    candidate, _ = _normalize_absolute_like(candidate)
                    if not candidate.startswith("/") and not _WINDOWS_DRIVE_RE.match(candidate):
                        candidate = posixpath.normpath(candidate)
                    if root is not None:
                        cand_path = Path(candidate)
                        try:
                            abs_cand = (
                                cand_path.resolve(strict=True)
                                if cand_path.is_absolute()
                                else (root / cand_path).resolve(strict=True)
                            )
                        except OSError:
                            abs_cand = None
                        if abs_cand is not None and abs_cand.is_relative_to(root):
                            return _relativize_posix(abs_cand, root)
                    norm = candidate
                    break

    # Normalize absolute paths (native, POSIX/Docker/CI, or Windows drive paths on POSIX)
    # to repo-relative POSIX paths.
    norm, is_abs_like = _normalize_absolute_like(norm)
    if root is not None:
        raw_p = Path(norm)
        if raw_p.is_absolute() or is_abs_like:
            if raw_p.is_absolute():
                rel = _relativize_posix(raw_p, root)
                if rel != norm:
                    return rel
            # Try CI/Docker/Windows prefixes like /github/workspace/<rel>, /app/<rel>, C:/work/<rel>
            remapped = _strip_ci_prefix(norm, root)
            if remapped is not None:
                return remapped
        else:
            cleaned = posixpath.normpath(norm)
            if cleaned.startswith("./"):
                cleaned = cleaned[2:]
            return cleaned

    cleaned = norm if is_abs_like else posixpath.normpath(norm)
    return cleaned[2:] if cleaned.startswith("./") else cleaned


def _match_path_prefix(path: str, pattern: str) -> str | None:
    """Match a coverage.py `[paths]` prefix pattern with `*` wildcards."""
    if not pattern:
        return None
    # Convert glob pattern prefix into regex matching prefix + "/" + remainder
    parts = pattern.split("*")
    regex_str = "^" + ".*".join(re.escape(p) for p in parts) + r"(?:/(.*))?$"
    m = re.match(regex_str, path)
    if m is None:
        return None
    return m.group(1) or ""


def _relativize_posix(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return path.as_posix()


def _strip_ci_prefix(norm_path: str, root: Path) -> str | None:
    """Attempt to map an unreachable absolute CI/Docker/Windows path onto a repo-contained file."""
    root_resolved = root.resolve()
    drive_match = _WINDOWS_DRIVE_RE.match(norm_path)
    stripped = "/" + drive_match.group(1) if drive_match is not None else norm_path
    collapsed = posixpath.normpath(stripped)
    parts = [p for p in collapsed.split("/") if p and p not in {".", ".."}]
    # Try stripping leading directory prefixes (starting at idx=0 when a Windows drive was stripped
    # so `C:/src/pkg/mod.py` -> `src/pkg/mod.py` also resolves, and idx>=1 for POSIX prefixes).
    start_idx = 0 if drive_match is not None else 1
    for idx in range(start_idx, len(parts)):
        suffix = "/".join(parts[idx:])
        try:
            resolved = (root_resolved / suffix).resolve(strict=True)
        except OSError:
            continue
        if resolved.is_file() and resolved.is_relative_to(root_resolved):
            return resolved.relative_to(root_resolved).as_posix()
    return None


def _match_coverage_pattern(rel_posix: str, abs_posix: str, pattern: str, root: Path | None) -> bool:
    """Match a coverage.py omit/include glob pattern against a file path."""
    pat = pattern.replace("\\", "/").strip()
    if not pat:
        return False

    # coverage.py uses fnmatch with `/` awareness and resolves relative patterns against cwd/root.
    candidates = [rel_posix, abs_posix]
    if pat.startswith("./"):
        pat = pat[2:]

    if root is not None and not pat.startswith("/") and not pat.startswith("*"):
        abs_pat = f"{root.resolve().as_posix().rstrip('/')}/{pat}"
        if fnmatch.fnmatch(abs_posix, abs_pat):
            return True

    for cand in candidates:
        if fnmatch.fnmatch(cand, pat):
            return True
        if not pat.startswith("*") and not pat.startswith("/"):
            if cand == pat or cand.startswith(pat.rstrip("/") + "/"):
                return True
            if pat.endswith("/*") and cand.startswith(pat[:-1]):
                return True
    return False


def file_matches_config_filters(
    rel_posix: str,
    abs_path: Path | None,
    config: CoverageConfig | None,
    *,
    repo_root: Path | None = None,
    use_report_filters: bool = True,
) -> bool:
    """Check whether a file passes coverage.py include/omit filters."""
    if config is None:
        return True

    root = repo_root.resolve() if repo_root is not None else config.config_root
    abs_posix = (
        abs_path.resolve().as_posix()
        if abs_path is not None
        else ((root / rel_posix).as_posix() if root is not None else rel_posix)
    )

    includes = config.report_include if use_report_filters and config.report_include else config.include
    omits = (
        tuple(dict.fromkeys((*config.run_omit, *config.report_omit)))
        if use_report_filters
        else config.run_omit
    )

    if includes and not any(
        _match_coverage_pattern(rel_posix, abs_posix, p, root) for p in includes
    ):
        return False

    return not (
        omits and any(_match_coverage_pattern(rel_posix, abs_posix, p, root) for p in omits)
    )


def is_in_source_scope(
    rel_posix: str,
    config: CoverageConfig | None,
    repo_root: Path | None = None,
) -> bool:
    """Check whether a file is inside `[run] source` / `source_pkgs` scope."""
    if config is None or (not config.source and not config.source_pkgs):
        return True

    norm = rel_posix.replace("\\", "/").lstrip("./")
    for src in config.source:
        s = src.replace("\\", "/").strip().strip("./").rstrip("/")
        if not s:
            continue
        if norm == s or norm.startswith(s + "/"):
            return True
        # Package name in `source` (e.g., `source = ["cqt"]` when file is `src/cqt/...`)
        pkg_path = s.replace(".", "/")
        if norm == pkg_path or norm.startswith(pkg_path + "/") or f"/{pkg_path}/" in f"/{norm}":
            return True

    for pkg in config.source_pkgs:
        pkg_path = pkg.replace(".", "/").strip("/")
        if norm.startswith(pkg_path + "/") or f"/{pkg_path}/" in f"/{norm}":
            return True

    # Handle case where repo_root matches a source directory name
    return repo_root is not None and any(
        os.path.normpath(s) in {".", repo_root.name} for s in config.source
    )
