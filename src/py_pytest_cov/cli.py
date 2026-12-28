"""Zero-dependency CLI for py-pytest-cov."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .analyzer import analyze_repository, discover_coverage_artifacts
from .config import load_coverage_config
from .formatters import format_text_report, to_coverage_json, to_enaible_json
from .models import CoverageConfig, CoverageReport
from .parsers import (
    merge_reports,
    parse_cobertura_xml,
    parse_coverage_json,
    parse_lcov,
)
from .sqlite_reader import combine_coverage_sqlite


def _load_single_artifact(
    path: Path,
    *,
    repo_root: Path | None,
    config: CoverageConfig | None,
    apply_filters: bool,
) -> CoverageReport:
    if not path.is_file():
        raise FileNotFoundError(f"Coverage artifact not found: {path}")
    with path.open("rb") as fh:
        header = fh.read(16)
    if header == b"SQLite format 3\x00":
        return combine_coverage_sqlite(
            [path],
            config=config,
            repo_root=repo_root,
            apply_filters=apply_filters,
        )
    suffix = path.suffix.lower()
    if suffix == ".json":
        return parse_coverage_json(path, repo_root=repo_root, config=config)
    if suffix == ".xml":
        return parse_cobertura_xml(path, repo_root=repo_root, config=config)
    if suffix == ".info" or path.name.endswith("lcov.info"):
        return parse_lcov(path, repo_root=repo_root, config=config)
    raise ValueError(f"Unsupported coverage artifact format: {path}")


def _emit_report(
    report: CoverageReport,
    *,
    fmt: str,
    show_missing: bool,
    output_path: str | None,
) -> None:
    if fmt == "coverage-json":
        rendered = json.dumps(to_coverage_json(report), indent=2) + "\n"
    elif fmt == "enaible-json":
        rendered = json.dumps(to_enaible_json(report), indent=2) + "\n"
    else:
        rendered = format_text_report(report, show_missing=show_missing)

    if output_path:
        Path(output_path).write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="py-pytest-cov",
        description="Zero-dependency pure-Python coverage.py / pytest-cov analyzer and CLI.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"py-pytest-cov {__version__}",
    )
    sub = parser.add_subparsers(dest="command")

    # report
    p_rep = sub.add_parser("report", help="Read a coverage artifact (.coverage, JSON, XML, LCOV) and print a report.")
    p_rep.add_argument("artifact", nargs="?", default=".coverage", help="Path to coverage artifact (default: .coverage)")
    p_rep.add_argument("--repo-root", default=None, help="Repository root for path normalization and config lookup")
    p_rep.add_argument("--config", default=None, help="Explicit coverage config file (.coveragerc, pyproject.toml, setup.cfg)")
    p_rep.add_argument("--no-config-filters", action="store_true", help="Ignore include/omit filters from coverage config")
    p_rep.add_argument("--show-missing", "-m", action="store_true", help="Show missing line ranges in text report")
    p_rep.add_argument("--json", dest="fmt", action="store_const", const="coverage-json", default="text", help="Emit coverage.py JSON format")
    p_rep.add_argument("--enaible-json", dest="fmt", action="store_const", const="enaible-json", help="Emit unified Enaible JSON format")
    p_rep.add_argument("--output", "-o", default=None, help="Write output to file instead of stdout")

    # combine
    p_comb = sub.add_parser("combine", help="Combine multiple .coverage.* shards or coverage artifacts.")
    p_comb.add_argument("artifacts", nargs="+", help="Paths to .coverage* shards or JSON/XML/LCOV artifacts")
    p_comb.add_argument("--repo-root", default=None, help="Repository root for path normalization and config lookup")
    p_comb.add_argument("--config", default=None, help="Explicit coverage config file")
    p_comb.add_argument("--no-config-filters", action="store_true", help="Ignore include/omit filters from coverage config")
    p_comb.add_argument("--show-missing", "-m", action="store_true", help="Show missing line ranges in text report")
    p_comb.add_argument("--json", dest="fmt", action="store_const", const="coverage-json", default="text", help="Emit coverage.py JSON format")
    p_comb.add_argument("--enaible-json", dest="fmt", action="store_const", const="enaible-json", help="Emit unified Enaible JSON format")
    p_comb.add_argument("--output", "-o", default=None, help="Write output to file instead of stdout")

    # check
    p_chk = sub.add_parser("check", help="Evaluate coverage against fail_under threshold (exits 0 on pass, 1 on fail).")
    p_chk.add_argument("target", nargs="?", default=".", help="Repository directory or coverage artifact path (default: .)")
    p_chk.add_argument("--config", default=None, help="Explicit coverage config file")
    p_chk.add_argument("--fail-under", type=float, default=None, help="Override fail_under percentage threshold")
    p_chk.add_argument("--artifact", action="append", default=None, help="Explicit coverage artifact path(s)")
    p_chk.add_argument("--json", dest="fmt", action="store_const", const="enaible-json", default="text", help="Emit JSON output")

    # analyze
    p_ana = sub.add_parser("analyze", help="Analyze a Python repository (runtime artifacts + AST reachability).")
    p_ana.add_argument("repo", nargs="?", default=".", help="Repository directory to analyze (default: .)")
    p_ana.add_argument("--artifact", action="append", default=None, help="Explicit coverage artifact path(s)")
    p_ana.add_argument("--config", default=None, help="Explicit coverage config file")
    p_ana.add_argument("--no-config-filters", action="store_true", help="Ignore include/omit filters from coverage config")
    p_ana.add_argument("--no-reachability", action="store_true", help="Skip static AST reachability graph")
    p_ana.add_argument("--run-tests", action="store_true", help="Opt-in: run Python test suite with coverage into a temp dir when no artifact exists")
    p_ana.add_argument("--timeout", type=float, default=300.0, help="Timeout in seconds for opt-in --run-tests (default: 300)")
    p_ana.add_argument("--runner-cmd", default=None, help="Optional custom command override for --run-tests (parsed with shlex, executed with shell=False)")
    p_ana.add_argument("--show-missing", "-m", action="store_true", help="Show missing line ranges in text report")
    p_ana.add_argument("--json", dest="fmt", action="store_const", const="enaible-json", default="text", help="Emit unified Enaible JSON format")
    p_ana.add_argument("--coverage-json", dest="fmt", action="store_const", const="coverage-json", help="Emit coverage.py JSON format")
    p_ana.add_argument("--fail-under", type=float, default=None, help="Exit 1 if runtime coverage_pct is below threshold")
    p_ana.add_argument("--output", "-o", default=None, help="Write output to file instead of stdout")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 0

    try:
        if args.command == "report":
            art = Path(args.artifact).resolve()
            root = Path(args.repo_root).resolve() if args.repo_root else art.parent
            cfg = (
                load_coverage_config(root, config_file=args.config)
                if (args.config or not args.no_config_filters)
                else CoverageConfig(config_root=root)
            )
            report = _load_single_artifact(
                art,
                repo_root=root,
                config=cfg,
                apply_filters=not args.no_config_filters,
            )
            _emit_report(report, fmt=args.fmt, show_missing=args.show_missing, output_path=args.output)
            return 0

        if args.command == "combine":
            paths = [Path(a).resolve() for a in args.artifacts]
            root = Path(args.repo_root).resolve() if args.repo_root else paths[0].parent
            cfg = (
                load_coverage_config(root, config_file=args.config)
                if (args.config or not args.no_config_filters)
                else CoverageConfig(config_root=root)
            )
            sqlite_paths: list[Path] = []
            other_paths: list[Path] = []
            for p in paths:
                with p.open("rb") as fh:
                    hdr = fh.read(16)
                if hdr == b"SQLite format 3\x00":
                    sqlite_paths.append(p)
                else:
                    other_paths.append(p)
            parts: list[CoverageReport] = []
            if sqlite_paths:
                parts.append(
                    combine_coverage_sqlite(
                        sqlite_paths,
                        config=cfg,
                        repo_root=root,
                        apply_filters=not args.no_config_filters,
                    )
                )
            for p in other_paths:
                parts.append(
                    _load_single_artifact(
                        p,
                        repo_root=root,
                        config=cfg,
                        apply_filters=not args.no_config_filters,
                    )
                )
            report = merge_reports(parts)
            _emit_report(report, fmt=args.fmt, show_missing=args.show_missing, output_path=args.output)
            return 0

        if args.command == "check":
            target = Path(args.target).resolve()
            if target.is_file():
                root = target.parent
                cfg = load_coverage_config(root, config_file=args.config)
                report = _load_single_artifact(target, repo_root=root, config=cfg, apply_filters=True)
            else:
                root = target
                cfg = load_coverage_config(root, config_file=args.config)
                art_paths = (
                    [Path(a) for a in args.artifact]
                    if args.artifact
                    else discover_coverage_artifacts(root, config=cfg)
                )
                if not art_paths:
                    sys.stderr.write(f"No coverage artifacts found under {root}\n")
                    return 2
                report = analyze_repository(
                    root,
                    artifacts=art_paths,
                    config=cfg,
                    include_reachability=False,
                )

            threshold = args.fail_under if args.fail_under is not None else cfg.fail_under
            _emit_report(report, fmt=args.fmt, show_missing=False, output_path=None)
            if threshold is not None:
                actual = report.summary.coverage_pct
                if actual is None or actual + 1e-9 < threshold:
                    sys.stderr.write(
                        f"FAIL: Total coverage ({actual if actual is not None else 'unmeasured'}%) "
                        f"is below fail_under={threshold}%\n"
                    )
                    return 1
            return 0

        if args.command == "analyze":
            root = Path(args.repo).resolve()
            runner_cmd = shlex.split(args.runner_cmd) if args.runner_cmd else None
            report = analyze_repository(
                root,
                artifacts=args.artifact,
                config_file=args.config,
                apply_config_filters=not args.no_config_filters,
                include_reachability=not args.no_reachability,
                run_tests=args.run_tests,
                timeout_seconds=args.timeout,
                runner_command=runner_cmd,
            )
            _emit_report(report, fmt=args.fmt, show_missing=args.show_missing, output_path=args.output)
            threshold = args.fail_under
            if threshold is not None:
                actual = report.summary.coverage_pct
                if actual is None or actual + 1e-9 < threshold:
                    return 1
            return 0

    except (FileNotFoundError, ValueError, OSError) as exc:
        sys.stderr.write(f"py-pytest-cov error: {exc}\n")
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
