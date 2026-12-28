"""Hermetic unit tests for AST reachability, facades, harnesses, and epistemic separation."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_pytest_cov import (
    analyze_repository,
    analyze_repository_reachability,
    compute_static_reachability,
)


def test_facade_reexport_and_src_init_stripping(tmp_path: Path) -> None:
    # Mirrors httpx + click + itsdangerous layouts
    (tmp_path / "src" / "mylib").mkdir(parents=True)
    (tmp_path / "src" / "mylib" / "__init__.py").write_text(
        '"""Public facade."""\n'
        "from ._client import Client\n"
        "from ._models import Request\n"
        '__all__ = ["Client", "Request"]\n',
        encoding="utf-8",
    )
    (tmp_path / "src" / "mylib" / "_client.py").write_text(
        "from ._json import dumps\nclass Client:\n    def send(self) -> str:\n        return dumps({})\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "mylib" / "_models.py").write_text(
        "class Request:\n    pass\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "mylib" / "_json.py").write_text(
        "def dumps(obj: object) -> str:\n    return str(obj)\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "mylib" / "submod.py").write_text(
        "def helper() -> int:\n    return 1\n",
        encoding="utf-8",
    )

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests" / "conftest.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests" / "test_public.py").write_text(
        "import mylib\n"
        "from mylib import submod\n"
        "def test_all() -> None:\n"
        "    assert mylib.Client and submod.helper() == 1\n",
        encoding="utf-8",
    )

    rep = analyze_repository(tmp_path)
    fmap = rep.file_map()

    # Strict epistemic separation: no runtime artifacts -> mode=static_reachability, coverage_pct=None
    assert rep.mode == "static_reachability"
    assert rep.summary.coverage_pct is None

    # Pure re-export __init__.py marked non_executable
    assert fmap["src/mylib/__init__.py"].status == "non_executable"
    assert fmap["src/mylib/__init__.py"].classification_reason == "pure_reexport_init"

    # Transitive facade + private helper reached!
    assert fmap["src/mylib/_client.py"].reachability is not None
    assert fmap["src/mylib/_client.py"].reachability.reached is True
    assert fmap["src/mylib/_client.py"].reachability.level == "facade_reexport"
    assert fmap["src/mylib/_models.py"].reachability is not None
    assert fmap["src/mylib/_models.py"].reachability.reached is True
    assert fmap["src/mylib/_json.py"].reachability is not None
    assert fmap["src/mylib/_json.py"].reachability.reached is True
    # `from mylib import submod` resolved directly to `src/mylib/submod.py`!
    assert fmap["src/mylib/submod.py"].reachability is not None
    assert fmap["src/mylib/submod.py"].reachability.level == "direct_import"

    # conftest.py and tests/__init__.py classified as test_helper (never unlinked_test)
    assert fmap["tests/conftest.py"].role == "test_helper"
    assert fmap["tests/__init__.py"].role == "test_helper"
    assert rep.diagnostics.unlinked_test_files == 0


def test_nested_src_monorepo_and_evaluation_specs_hygiene(tmp_path: Path) -> None:
    # Mirrors airflow nested */src/ + raidar evaluation/ + enaible specs/ + alembic migrations
    (tmp_path / "providers" / "aws" / "src" / "acme" / "aws").mkdir(parents=True)
    (tmp_path / "providers" / "aws" / "src" / "acme" / "aws" / "s3.py").write_text(
        "def upload() -> bool:\n    return True\n", encoding="utf-8"
    )
    (tmp_path / "orchestrator" / "src" / "raidar" / "evaluation").mkdir(parents=True)
    (tmp_path / "orchestrator" / "src" / "raidar" / "evaluation" / "scorer.py").write_text(
        "def score() -> int:\n    return 100\n", encoding="utf-8"
    )
    (tmp_path / "src" / "app" / "specs").mkdir(parents=True)
    (tmp_path / "src" / "app" / "specs" / "schema.py").write_text(
        "SCHEMA = {}\n", encoding="utf-8"
    )
    (tmp_path / "migrations" / "versions").mkdir(parents=True)
    (tmp_path / "migrations" / "versions" / "001_init.py").write_text(
        "def upgrade() -> None:\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "src" / "app" / "types.pyi").write_text(
        "def f(x: int) -> int: ...\n", encoding="utf-8"
    )

    (tmp_path / "providers" / "aws" / "tests").mkdir(parents=True)
    (tmp_path / "providers" / "aws" / "tests" / "test_s3.py").write_text(
        "from acme.aws.s3 import upload\ndef test_up() -> None:\n    assert upload()\n",
        encoding="utf-8",
    )

    rep = analyze_repository(tmp_path)
    fmap = rep.file_map()

    assert fmap["providers/aws/src/acme/aws/s3.py"].reachability is not None
    assert fmap["providers/aws/src/acme/aws/s3.py"].reachability.level == "direct_import"
    assert fmap["orchestrator/src/raidar/evaluation/scorer.py"].role == "production"
    assert fmap["src/app/specs/schema.py"].role == "production"
    assert fmap["migrations/versions/001_init.py"].role == "migration"
    assert fmap["src/app/types.pyi"].status == "non_executable"


def test_component_mirror_no_cross_component_fps_and_dynamic_harnesses(tmp_path: Path) -> None:
    # Mirrors home-assistant/core components + fastapi importlib + pytest pytester
    for comp in ("hue", "mqtt"):
        p = tmp_path / "homeassistant" / "components" / comp
        p.mkdir(parents=True)
        (p / "sensor.py").write_text(f"DOMAIN = '{comp}'\n", encoding="utf-8")

    (tmp_path / "tests" / "components" / "hue").mkdir(parents=True)
    (tmp_path / "tests" / "components" / "hue" / "test_sensor.py").write_text(
        "async def test_hue(hass):\n"
        "    await hass.config_entries.async_setup('entry')\n",
        encoding="utf-8",
    )

    # importlib + pytester
    (tmp_path / "docs_src" / "tutorial").mkdir(parents=True)
    (tmp_path / "docs_src" / "tutorial" / "app01.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests" / "test_docs.py").write_text(
        "import importlib\n"
        "def test_doc():\n"
        "    importlib.import_module('docs_src.tutorial.app01')\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "test_plugin.py").write_text(
        "def test_cli(pytester):\n"
        "    pytester.makepyfile('def test_x(): assert True')\n"
        "    pytester.runpytest()\n",
        encoding="utf-8",
    )

    rep = analyze_repository(tmp_path)
    fmap = rep.file_map()

    # Hue sensor reached by hue test; MQTT sensor MUST NOT be cross-linked!
    hue_reach = fmap["homeassistant/components/hue/sensor.py"].reachability
    mqtt_reach = fmap["homeassistant/components/mqtt/sensor.py"].reachability
    assert hue_reach is not None and hue_reach.reached is True
    assert hue_reach.level == "component_mirror"
    assert mqtt_reach is not None and mqtt_reach.reached is False

    # Harnesses detected cleanly
    assert "importlib_dynamic" in rep.diagnostics.harness_paradigms
    assert "pytester" in rep.diagnostics.harness_paradigms
    assert "component_mirror_async_setup" in rep.diagnostics.harness_paradigms
    assert rep.diagnostics.pytester_test_files == 1
    assert rep.diagnostics.unlinked_test_files == 0


def test_analyze_repository_reachability_skips_symlinks_and_escaping_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src" / "app").mkdir(parents=True)
    (repo / "src" / "app" / "real.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")

    outside = tmp_path / "outside"
    outside.mkdir()
    secret_file = outside / "secret.py"
    secret_file.write_text("SECRET = 42\n", encoding="utf-8")

    try:
        (repo / "src" / "app" / "escape_file.py").symlink_to(secret_file)
        (repo / "src" / "app" / "escape_dir").symlink_to(outside, target_is_directory=True)
        (repo / "src" / "app" / "internal_alias.py").symlink_to(repo / "src" / "app" / "real.py")
    except OSError:
        return  # Windows without symlink privileges

    result = analyze_repository_reachability(repo)
    assert "src/app/real.py" in result.files
    assert "src/app/escape_file.py" not in result.files
    assert "src/app/escape_dir/secret.py" not in result.files
    assert "src/app/internal_alias.py" not in result.files


def test_compute_static_reachability_in_memory_and_transitive_depth() -> None:
    prod_texts = {
        "packages/core/src/mylib/__init__.py": (
            "from ._lvl1 import Client\n"
            "__all__ = ['Client']\n"
        ),
        "packages/core/src/mylib/_lvl1.py": (
            "from ._lvl2 import Transport\n"
            "class Client:\n"
            "    pass\n"
        ),
        "packages/core/src/mylib/_lvl2.py": (
            "from ._lvl3 import Socket\n"
            "class Transport:\n"
            "    pass\n"
        ),
        "packages/core/src/mylib/_lvl3.py": (
            "class Socket:\n"
            "    pass\n"
        ),
        "packages/core/src/mylib/submod.py": "def fn() -> int:\n    return 1\n",
        "packages/core/src/mylib/unused.py": "def dead() -> None:\n    pass\n",
    }
    test_texts = {
        "packages/core/tests/test_client.py": (
            "import mylib\n"
            "from mylib import submod\n"
            "def test_ok():\n"
            "    assert mylib.Client and submod.fn() == 1\n"
        ),
    }

    # Default max_transitive_depth=3 reaches _lvl1 (hop 1), _lvl2 (hop 2), _lvl3 (hop 3)
    r3 = compute_static_reachability(prod_texts, test_texts, max_transitive_depth=3)
    assert r3["packages/core/src/mylib/submod.py"].level == "direct_import"
    assert r3["packages/core/src/mylib/_lvl1.py"].level == "facade_reexport"
    assert r3["packages/core/src/mylib/_lvl2.py"].level == "facade_reexport"
    assert r3["packages/core/src/mylib/_lvl3.py"].level == "facade_reexport"
    assert r3["packages/core/src/mylib/unused.py"].reached is False

    # Depth 1 stops after _lvl1
    r1 = compute_static_reachability(prod_texts, test_texts, max_transitive_depth=1)
    assert r1["packages/core/src/mylib/_lvl1.py"].reached is True
    assert r1["packages/core/src/mylib/_lvl2.py"].reached is False
    assert r1["packages/core/src/mylib/_lvl3.py"].reached is False

    # Depth 0 disables transitive re-export expansion completely (only direct imports remain)
    r0 = compute_static_reachability(prod_texts, test_texts, max_transitive_depth=0)
    assert r0["packages/core/src/mylib/__init__.py"].level == "direct_import"
    assert r0["packages/core/src/mylib/submod.py"].level == "direct_import"
    assert r0["packages/core/src/mylib/_lvl1.py"].reached is False

    with pytest.raises(ValueError, match="max_transitive_depth"):
        compute_static_reachability(prod_texts, test_texts, max_transitive_depth=-1)

