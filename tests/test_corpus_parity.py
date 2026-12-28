"""10-repo Python corpus structural and runtime parity tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_pytest_cov import analyze_repository

CORPUS: dict[str, Path] = {
    "raidar": Path("/Users/adamjackson/Projects/work/raidar"),
    "code-quality-training": Path("/Users/adamjackson/Projects/work/code-quality-training"),
    "enaible-analyzers": Path("/Users/adamjackson/Projects/work/enaible-analyzers"),
    "httpx": Path("/Users/adamjackson/Projects/work/enaible-analyzers/.repo-test-suite/public-corpus/python/httpx"),
    "fastapi": Path("/Users/adamjackson/Projects/work/enaible-analyzers/.repo-test-suite/public-corpus/python/fastapi"),
    "pytest": Path("/Users/adamjackson/Projects/work/enaible-analyzers/.repo-test-suite/public-corpus/python/pytest"),
    "click": Path("/Users/adamjackson/Projects/work/enaible-analyzers/.repo-test-suite/public-corpus/python/click"),
    "itsdangerous": Path("/Users/adamjackson/Projects/work/enaible-analyzers/.repo-test-suite/public-corpus/python/itsdangerous"),
    "airflow": Path("/Users/adamjackson/Projects/work/enaible-analyzers/.repo-test-suite/large-corpus/python/airflow"),
    "core": Path("/Users/adamjackson/Projects/work/enaible-analyzers/.repo-test-suite/large-corpus/python/core"),
}


def _require_repo(name: str) -> Path:
    path = CORPUS[name]
    if not path.is_dir():
        pytest.skip(f"Corpus repo not cloned locally: {path}")
    return path


@pytest.mark.corpus
def test_corpus_httpx_facade_links_all_private_modules() -> None:
    repo = _require_repo("httpx")
    rep = analyze_repository(repo)
    assert rep.mode == "static_reachability"
    assert rep.summary.coverage_pct is None

    prod_exec = [
        f
        for f in rep.files
        if f.role == "production" and f.status != "non_executable" and f.path.startswith("httpx/")
    ]
    private_mods = [f for f in prod_exec if Path(f.path).name.startswith("_")]
    assert len(private_mods) >= 17
    unreached = [f.path for f in private_mods if not (f.reachability and f.reachability.reached)]
    assert unreached == []


@pytest.mark.corpus
def test_corpus_fastapi_facade_and_importlib_docs_tests() -> None:
    repo = _require_repo("fastapi")
    rep = analyze_repository(repo)
    fmap = rep.file_map()
    apps = fmap["fastapi/applications.py"]
    assert apps.reachability is not None and apps.reachability.reached is True
    assert rep.diagnostics.dynamic_importlib_links >= 100
    assert "importlib_dynamic" in rep.diagnostics.harness_paradigms


@pytest.mark.corpus
def test_corpus_pytest_src_init_and_pytester_harness() -> None:
    repo = _require_repo("pytest")
    rep = analyze_repository(repo)
    fmap = rep.file_map()
    cfg_init = fmap["src/_pytest/config/__init__.py"]
    assert cfg_init.reachability is not None and cfg_init.reachability.reached is True
    assert rep.diagnostics.pytester_test_files >= 40
    assert "pytester" in rep.diagnostics.harness_paradigms


@pytest.mark.corpus
def test_corpus_click_and_itsdangerous() -> None:
    click_repo = _require_repo("click")
    click_rep = analyze_repository(click_repo)
    assert click_rep.diagnostics.facade_links >= 100
    click_prod = [f for f in click_rep.files if f.role == "production" and f.status != "non_executable"]
    click_reached = [f for f in click_prod if f.reachability and f.reachability.reached]
    assert len(click_reached) / len(click_prod) >= 0.85

    its_repo = _require_repo("itsdangerous")
    its_rep = analyze_repository(its_repo)
    js = its_rep.file_map()["src/itsdangerous/_json.py"]
    assert js.reachability is not None and js.reachability.reached is True


@pytest.mark.corpus
def test_corpus_enaible_analyzers_runtime_sqlite_and_specs_role() -> None:
    repo = _require_repo("enaible-analyzers")
    rep = analyze_repository(repo)
    assert rep.config is not None
    assert rep.config.fail_under == 85.0

    if (repo / ".coverage").is_file():
        # Must read root .coverage SQLite directly in runtime/hybrid mode (not static fallback!)
        assert rep.mode in {"runtime", "hybrid"}
        assert rep.summary.files_measured >= 3
        assert rep.summary.coverage_pct is not None
        assert any(a.endswith("/.coverage") for a in rep.artifacts)
    else:
        # Without a runtime artifact on disk, strict epistemic separation leaves coverage_pct=None
        assert rep.mode == "static_reachability"
        assert rep.summary.coverage_pct is None

    # `specs/` inside src/ must remain production
    spec_files = [
        f for f in rep.files if "src/enaible/workflows/analyzer_skills/specs/" in f.path
    ]
    assert len(spec_files) >= 5
    assert all(f.role == "production" for f in spec_files)


@pytest.mark.corpus
def test_corpus_raidar_nested_src_and_evaluation_role() -> None:
    repo = _require_repo("raidar")
    rep = analyze_repository(repo)
    # Must resolve nested orchestrator/src/raidar/ imports (hundreds/thousands, not 1!)
    assert rep.diagnostics.direct_import_links >= 500
    eval_files = [
        f for f in rep.files if "orchestrator/src/raidar/evaluation/" in f.path
    ]
    assert len(eval_files) >= 40
    assert all(f.role == "production" for f in eval_files)
    # Must NOT walk `.cache/` dot directories
    assert not any(f.path.startswith(".cache/") for f in rep.files)


@pytest.mark.corpus
def test_corpus_code_quality_training_config_and_reachability() -> None:
    repo = _require_repo("code-quality-training")
    rep = analyze_repository(repo)
    assert rep.config is not None
    assert rep.config.fail_under == 95.0
    assert rep.config.branch is True
    assert rep.diagnostics.direct_import_links >= 100


@pytest.mark.corpus
def test_corpus_airflow_nested_src_monorepo_and_non_exec_inits() -> None:
    repo = _require_repo("airflow")
    rep = analyze_repository(repo)
    # Old enaible got 0/4208 imports; py-pytest-cov must resolve thousands!
    assert rep.diagnostics.direct_import_links >= 5000
    assert rep.summary.files_non_executable >= 300


@pytest.mark.corpus
def test_corpus_home_assistant_core_zero_cross_component_fps() -> None:
    repo = _require_repo("core")
    rep = analyze_repository(repo)
    assert rep.diagnostics.component_mirror_links >= 10000

    # Assert ZERO cross-component mirror/stem false positives!
    cross_comp_fps = 0
    for f in rep.files:
        if f.role != "production" or not f.path.startswith("homeassistant/components/"):
            continue
        comp = f.path.split("/")[2]
        if f.reachability is None:
            continue
        for lk in f.reachability.linked_tests:
            if lk.reason in {"component_mirror", "scoped_mirror"} and lk.test_path.startswith(
                "tests/components/"
            ):
                tcomp = lk.test_path.split("/")[2]
                if tcomp != comp:
                    cross_comp_fps += 1
    assert cross_comp_fps == 0
