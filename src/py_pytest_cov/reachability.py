"""AST-accurate Python module graph, facade traversal, harness detection, and role hygiene."""

from __future__ import annotations

import ast
import os
from collections import defaultdict, deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .ast_analyzer import _classify_non_executable_ast
from .models import (
    AnalysisDiagnostics,
    FileRole,
    ReachabilityInfo,
    ReachabilityLevel,
    TestLink,
)

SKIP_DIRS: frozenset[str] = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    ".tox",
    ".nox",
    ".cache",
    ".build",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "node_modules",
    "dist",
    "build",
    ".eggs",
    "htmlcov",
    ".repo-test-suite",
    ".worktrees",
    "site-packages",
    ".idea",
    ".vscode",
    "var",
})

_TEST_DIR_NAMES: frozenset[str] = frozenset({
    "tests",
    "test",
    "testing",
    "unit_tests",
    "integration_tests",
    "e2e_tests",
})

_TEST_DIR_SUFFIXES: tuple[str, ...] = ("-tests", "_tests")

_BENCHMARK_TOP_DIRS: frozenset[str] = frozenset({"bench", "benchmarks"})
_DOCS_TOP_DIRS: frozenset[str] = frozenset({"docs", "doc", "docs_src"})
_EXAMPLE_TOP_DIRS: frozenset[str] = frozenset({"examples", "example"})
_SCRIPT_TOP_DIRS: frozenset[str] = frozenset({"scripts", "dev", "extra", "tools"})

_REACHABILITY_RANK: dict[ReachabilityLevel, int] = {
    "direct_import": 6,
    "facade_reexport": 5,
    "dynamic_importlib": 4,
    "component_mirror": 3,
    "scoped_mirror": 2,
    "pytester_harness": 1,
    "unreached": 0,
}


@dataclass
class DiscoveredFile:
    """Discovered Python file with AST-extracted role, module name, and imports."""

    rel_path: str
    abs_path: Path
    role: FileRole
    classification_reason: str
    is_non_executable: bool = False
    non_executable_reason: str = ""
    module_name: str | None = None
    package_root: str | None = None
    top_package: str | None = None
    # Imports: (module_str, imported_names_tuple, is_star)
    imports: list[tuple[str, tuple[str, ...], bool]] = field(default_factory=list)
    # Re-exports (for __init__.py and facade modules): target_module -> set of symbol names (empty = whole module)
    reexport_modules: set[str] = field(default_factory=set)
    reexport_symbols: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    # Top-level intra-package private helper imports (e.g., `from ._json import ...`)
    private_imports: set[str] = field(default_factory=set)
    # Dynamic / harness signals
    importlib_targets: set[str] = field(default_factory=set)
    importlib_prefixes: set[str] = field(default_factory=set)
    uses_pytester: bool = False
    uses_component_setup: bool = False
    setup_component_names: set[str] = field(default_factory=set)
    has_test_defs: bool = False
    unreadable: bool = False


@dataclass(frozen=True)
class RepoReachabilityResult:
    """Complete static AST discovery and reachability graph for a repository."""

    files: dict[str, DiscoveredFile]
    reachability: dict[str, ReachabilityInfo]
    diagnostics: AnalysisDiagnostics


def _is_test_dir_part(part: str) -> bool:
    low = part.lower()
    return low in _TEST_DIR_NAMES or low.endswith(_TEST_DIR_SUFFIXES)


def _find_src_roots(rel_paths: list[str]) -> list[str]:
    """Discover all `src/` and nested `*/src/` package roots in the repository."""
    src_roots: set[str] = set()
    for rel in rel_paths:
        parts = PurePosixPath(rel).parts
        for idx, part in enumerate(parts[:-1]):
            if part == "src":
                prefix = "/".join(parts[: idx + 1])
                src_roots.add(prefix)
    # Sort longest first so nested `*/src/` matches before shorter prefixes.
    return sorted(src_roots, key=lambda s: (-len(s.split("/")), s))


def _inside_src_root(rel: str, src_roots: list[str]) -> str | None:
    for root in src_roots:
        if rel.startswith(root + "/"):
            return root
    return None


def _classify_file_role(
    rel: str,
    src_root: str | None,
    *,
    has_test_defs: bool = False,
) -> tuple[FileRole, str]:
    """Classify Python file role with empirical hygiene rules from HANDOFF.md.

    Key guarantees:
    - `conftest.py` and `tests/**/__init__.py` -> `test_helper` (never `unlinked_test`).
    - Production packages named `evaluation/` or `specs/` inside `src/` stay `production`!
    - Alembic `migrations/versions/*.py` -> `migration`.
    """
    p = PurePosixPath(rel)
    parts = p.parts
    name = p.name

    if name.endswith(".pyi"):
        return "non_executable", "type_stub_pyi"

    if name == "conftest.py":
        return "test_helper", "pytest_conftest"

    # Check if inside any test directory (outside a `src/` package unless explicitly `tests/`)
    in_test_dir = any(_is_test_dir_part(part) for part in parts[:-1])
    is_test_filename = name.startswith("test_") or name.endswith("_test.py")

    if in_test_dir:
        if name == "__init__.py":
            return "test_helper", "test_package_init"
        if is_test_filename or has_test_defs:
            return "test", "test_file"
        return "test_helper", "test_support_module"

    if is_test_filename and src_root is None:
        return "test", "test_file"

    # Alembic / Django migrations
    lower_parts = [part.lower() for part in parts[:-1]]
    if "migrations" in lower_parts and name != "__init__.py":
        return "migration", "migration_file"
    if "alembic" in lower_parts and "versions" in lower_parts and name != "__init__.py":
        return "migration", "alembic_migration"

    # Inside a `src/` root: ALWAYS production (never misclassify `evaluation/` or `specs/`!)
    if src_root is not None:
        if is_test_filename:
            return "test", "in_src_test_file"
        return "production", "src_production_module"

    # Top-level non-production directories
    top = parts[0].lower() if len(parts) > 1 else ""
    if top in _BENCHMARK_TOP_DIRS:
        return "benchmark", "benchmark_dir"
    if top in _DOCS_TOP_DIRS:
        return "docs", "docs_dir"
    if top in _EXAMPLE_TOP_DIRS:
        return "example", "examples_dir"
    if top in _SCRIPT_TOP_DIRS:
        return "script", "scripts_dir"
    if name in {"setup.py", "noxfile.py", "fabfile.py", "tasks.py"} and len(parts) == 1:
        return "script", "root_build_script"

    return "production", "production_module"


def _compute_module_name(rel: str, src_root: str | None) -> tuple[str | None, str | None]:
    """Compute canonical Python dotted module name, stripping `*/src/` and `__init__.py` together."""
    if not rel.endswith(".py"):
        return None, None
    inner = rel[len(src_root) + 1 :] if src_root is not None else rel
    parts = list(PurePosixPath(inner).parts)
    if not parts:
        return None, None

    if parts[-1] == "__init__.py":
        parts = parts[:-1]
    else:
        parts[-1] = parts[-1][:-3]  # strip `.py`

    if not parts:
        return None, None

    # Validate segments look like Python module identifiers
    if not all(seg.isidentifier() for seg in parts):
        return None, None

    return ".".join(parts), parts[0]


def _resolve_relative_module(
    current_module: str | None,
    is_init: bool,
    level: int,
    module: str | None,
) -> str | None:
    """Resolve a relative `from .foo import bar` to an absolute dotted module path."""
    if level == 0:
        return module
    if not current_module:
        return None
    pkg_parts = current_module.split(".") if is_init else current_module.split(".")[:-1]
    up = level - 1
    if up > len(pkg_parts):
        return None
    base_parts = pkg_parts[: len(pkg_parts) - up] if up > 0 else pkg_parts
    if module:
        return ".".join([*base_parts, *module.split(".")])
    return ".".join(base_parts) if base_parts else None


def _extract_str_constant(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _extract_fstring_prefix(node: ast.JoinedStr) -> str | None:
    if node.values and isinstance(node.values[0], ast.Constant) and isinstance(node.values[0].value, str):
        prefix = node.values[0].value
        if "." in prefix or prefix.isidentifier():
            return prefix
    return None


def _inspect_ast(disc: DiscoveredFile, tree: ast.Module) -> None:
    """Single-pass AST extraction of imports, re-exports, test defs, and dynamic harnesses."""
    is_init = disc.rel_path.endswith("/__init__.py") or disc.rel_path == "__init__.py"
    is_pyi = disc.rel_path.endswith(".pyi")

    # Non-executable AST hygiene for production modules
    if disc.role == "production":
        is_non_exec, reason = _classify_non_executable_ast(
            tree,
            is_init_file=is_init,
            is_pyi=is_pyi,
        )
        disc.is_non_executable = is_non_exec
        disc.non_executable_reason = reason

    # Track top-level imports for re-export / private helper graph
    top_level_nodes = set(tree.body)
    # Also allow `try: from ._x import ... except ImportError: ...` and `if ...:` top-level re-exports
    reexport_candidate_stmts: list[ast.stmt] = []
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            reexport_candidate_stmts.append(stmt)
        elif isinstance(stmt, (ast.Try, ast.TryStar)):
            for sub in (*stmt.body, *stmt.orelse):
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    reexport_candidate_stmts.append(sub)
            for h in stmt.handlers:
                for sub in h.body:
                    if isinstance(sub, (ast.Import, ast.ImportFrom)):
                        reexport_candidate_stmts.append(sub)
        elif isinstance(stmt, ast.If):
            # Do not treat `if TYPE_CHECKING:` imports as runtime re-exports
            is_tc = (
                (isinstance(stmt.test, ast.Name) and stmt.test.id == "TYPE_CHECKING")
                or (isinstance(stmt.test, ast.Attribute) and stmt.test.attr == "TYPE_CHECKING")
            )
            if not is_tc:
                for sub in (*stmt.body, *stmt.orelse):
                    if isinstance(sub, (ast.Import, ast.ImportFrom)):
                        reexport_candidate_stmts.append(sub)

    reexport_set = set(reexport_candidate_stmts)

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_"):
                disc.has_test_defs = True
            # Detect pytest `pytester` / `testdir` fixture arguments
            arg_names = {
                *(a.arg for a in node.args.args),
                *(a.arg for a in node.args.kwonlyargs),
                *(a.arg for a in node.args.posonlyargs),
            }
            if arg_names & {"pytester", "testdir"}:
                disc.uses_pytester = True

        elif isinstance(node, ast.ClassDef):
            if node.name.startswith("Test"):
                disc.has_test_defs = True

        elif isinstance(node, ast.Import):
            for alias in node.names:
                disc.imports.append((alias.name, (), False))
                if (
                    node in reexport_set
                    and is_init
                    and disc.top_package
                    and (
                        alias.name == disc.top_package
                        or alias.name.startswith(disc.top_package + ".")
                    )
                ):
                        disc.reexport_modules.add(alias.name)
                        exposed = alias.asname or alias.name.split(".")[0]
                        disc.reexport_symbols[exposed].add(alias.name)

        elif isinstance(node, ast.ImportFrom):
            resolved = _resolve_relative_module(
                disc.module_name,
                is_init,
                node.level,
                node.module,
            )
            if not resolved:
                continue
            is_star = any(alias.name == "*" for alias in node.names)
            names = tuple(alias.name for alias in node.names if alias.name != "*")
            disc.imports.append((resolved, names, is_star))

            # Record facade re-exports for __init__.py and internal top-level private imports
            if node in reexport_set and disc.top_package:
                same_pkg = (
                    node.level > 0
                    or resolved == disc.top_package
                    or resolved.startswith(disc.top_package + ".")
                )
                if same_pkg:
                    if is_init:
                        if is_star:
                            disc.reexport_modules.add(resolved)
                        else:
                            for alias in node.names:
                                if alias.name == "*":
                                    continue
                                exposed = alias.asname or alias.name
                                child_mod = f"{resolved}.{alias.name}"
                                disc.reexport_modules.add(resolved)
                                disc.reexport_modules.add(child_mod)
                                disc.reexport_symbols[exposed].add(resolved)
                                disc.reexport_symbols[exposed].add(child_mod)
                    elif node in top_level_nodes:
                        # Top-level internal private module import (e.g., `from ._json import ...`)
                        last_seg = resolved.rsplit(".", 1)[-1]
                        if last_seg.startswith("_") and not last_seg.startswith("__"):
                            disc.private_imports.add(resolved)
                        for alias in node.names:
                            if alias.name.startswith("_") and not alias.name.startswith("__"):
                                disc.private_imports.add(f"{resolved}.{alias.name}")

        elif isinstance(node, ast.Call):
            _inspect_call_node(disc, node)


def _inspect_call_node(disc: DiscoveredFile, node: ast.Call) -> None:
    """Detect dynamic imports (`importlib.import_module`) and harness calls (`pytester`, `async_setup`)."""
    func = node.func
    attr_name: str | None = None
    obj_name: str | None = None

    if isinstance(func, ast.Attribute):
        attr_name = func.attr
        if isinstance(func.value, ast.Name):
            obj_name = func.value.id
        elif isinstance(func.value, ast.Attribute):
            obj_name = func.value.attr
    elif isinstance(func, ast.Name):
        attr_name = func.id

    if not attr_name:
        return

    # 1. `importlib.import_module(...)` or `import_module(...)`
    if attr_name == "import_module" and node.args:
        arg0 = node.args[0]
        lit = _extract_str_constant(arg0)
        if lit:
            disc.importlib_targets.add(lit)
        elif isinstance(arg0, ast.JoinedStr):
            pref = _extract_fstring_prefix(arg0)
            if pref:
                disc.importlib_prefixes.add(pref)

    # 2. `pytester.makepyfile` / `pytester.runpytest` / `testdir.makepyfile`
    if (
        attr_name in {"makepyfile", "runpytest", "runpytest_subprocess", "runpytest_inprocess"}
        and obj_name in {"pytester", "testdir"}
    ):
        disc.uses_pytester = True

    # 3. Home Assistant component setup harnesses (`async_setup_component`, `config_entries.async_setup`)
    if attr_name == "async_setup_component":
        disc.uses_component_setup = True
        if len(node.args) >= 2:
            comp = _extract_str_constant(node.args[1])
            if comp:
                disc.setup_component_names.add(comp)
    elif attr_name == "async_setup" and obj_name == "config_entries":
        disc.uses_component_setup = True


def _detect_component_subtree(rel_path: str) -> tuple[str, str] | None:
    """If path is under `tests/components/<comp>/...` or `<pkg>/components/<comp>/...`, return (kind, comp)."""
    parts = PurePosixPath(rel_path).parts
    for idx in range(len(parts) - 2):
        if parts[idx] == "components":
            comp = parts[idx + 1]
            kind = "test" if idx > 0 and _is_test_dir_part(parts[idx - 1]) else "prod"
            return kind, comp
    return None


def _test_mirror_key(test_rel: str) -> tuple[tuple[str, ...], str] | None:
    """Extract scoped `(subdir_parts, target_stem)` from a test path for strictly scoped mirroring.

    Example:
      - `tests/core/test_loader.py` -> `(("core",), "loader")`
      - `tests/test_utils.py` -> `((), "utils")`
    """
    p = PurePosixPath(test_rel)
    stem = p.stem
    if stem.startswith("test_"):
        target_stem = stem[5:]
    elif stem.endswith("_test"):
        target_stem = stem[:-5]
    else:
        return None
    if not target_stem:
        return None

    parts = p.parts
    # Find the test directory root segment
    test_idx: int | None = None
    for idx, part in enumerate(parts[:-1]):
        if _is_test_dir_part(part):
            test_idx = idx
            break
    if test_idx is None:
        return None

    subdirs = parts[test_idx + 1 : -1]
    return subdirs, target_stem


def _normalize_rel_posix(path: str) -> str:
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _build_reachability_result(
    discovered: dict[str, DiscoveredFile],
    src_roots: list[str],
    unreadable_files: list[str],
    *,
    max_transitive_depth: int | None = None,
) -> RepoReachabilityResult:
    """Build AST import, facade, harness, and mirror reachability graph from discovered files."""
    module_to_paths: dict[str, set[str]] = defaultdict(set)
    # Component index for strict component-mirror matching (e.g. homeassistant/components/<comp>/**)
    component_prod_paths: dict[str, set[str]] = defaultdict(set)
    # Scoped mirror index: (subdir_tuple, stem) -> set[prod_rel_path]
    scoped_prod_index: dict[tuple[tuple[str, ...], str], set[str]] = defaultdict(set)
    top_level_pkg_prod_index: dict[str, set[str]] = defaultdict(set)

    for rel, disc in discovered.items():
        mod_name = disc.module_name
        # Index production & docs_src modules into the module graph
        if mod_name and disc.role in {"production", "docs"}:
            module_to_paths[mod_name].add(rel)

        if disc.role == "production":
            comp_info = _detect_component_subtree(rel)
            if comp_info is not None and comp_info[0] == "prod":
                component_prod_paths[comp_info[1]].add(rel)

            # Build scoped mirror keys relative to package root (strip `*/src/<pkg>/` or `<pkg>/`)
            if mod_name:
                mod_parts = mod_name.split(".")
                if len(mod_parts) >= 2:
                    # Relative path inside the package: e.g. `core.loader` -> `(("core",), "loader")`
                    sub_key = (tuple(mod_parts[1:-1]), mod_parts[-1])
                    scoped_prod_index[sub_key].add(rel)
                    # Also include the package prefix itself: `(("pkg", "core"), "loader")`
                    full_key = (tuple(mod_parts[:-1]), mod_parts[-1])
                    scoped_prod_index[full_key].add(rel)
                    if len(mod_parts) == 2:
                        top_level_pkg_prod_index[mod_parts[1]].add(rel)
                else:
                    top_level_pkg_prod_index[mod_parts[0]].add(rel)

    # Step 3: Build transitive facade re-export and private-helper maps
    # module_name -> set of re-exported module_names (for __init__.py facades)
    facade_graph: dict[str, set[str]] = defaultdict(set)
    # (module_name, symbol) -> set of target module_names
    symbol_graph: dict[tuple[str, str], set[str]] = defaultdict(set)
    # module_name -> set of top-level private helper modules (`from ._helper import ...`)
    private_graph: dict[str, set[str]] = defaultdict(set)

    for disc in discovered.values():
        if not disc.module_name or disc.role != "production":
            continue
        mod = disc.module_name
        for target_mod in disc.reexport_modules:
            if target_mod in module_to_paths and target_mod != mod:
                facade_graph[mod].add(target_mod)
        for sym, target_mods in disc.reexport_symbols.items():
            for tm in target_mods:
                if tm in module_to_paths:
                    symbol_graph[(mod, sym)].add(tm)
        for priv_mod in disc.private_imports:
            if priv_mod in module_to_paths and priv_mod != mod:
                private_graph[mod].add(priv_mod)

    # Memoized bounded transitive closure over facade + private helper graph
    facade_closure_cache: dict[str, set[str]] = {}

    def expand_facade(start_mod: str, *, initial_depth: int = 1) -> set[str]:
        if max_transitive_depth is not None and initial_depth > max_transitive_depth:
            return set()
        if initial_depth == 1:
            cached = facade_closure_cache.get(start_mod)
            if cached is not None:
                return cached
        visited: set[str] = set()
        queue: deque[tuple[str, int]] = deque()
        for nxt in facade_graph.get(start_mod, ()):
            if nxt != start_mod:
                queue.append((nxt, initial_depth))
        for nxt in private_graph.get(start_mod, ()):
            if nxt != start_mod:
                queue.append((nxt, initial_depth))
        while queue:
            cur, depth = queue.popleft()
            if cur in visited:
                continue
            if max_transitive_depth is not None and depth > max_transitive_depth:
                continue
            visited.add(cur)
            next_depth = depth + 1
            if max_transitive_depth is not None and next_depth > max_transitive_depth:
                continue
            for nxt in facade_graph.get(cur, ()):
                if nxt not in visited and nxt != start_mod:
                    queue.append((nxt, next_depth))
            for nxt in private_graph.get(cur, ()):
                if nxt not in visited and nxt != start_mod:
                    queue.append((nxt, next_depth))
        if initial_depth == 1:
            facade_closure_cache[start_mod] = visited
        return visited

    private_closure_cache: dict[str, set[str]] = {}

    def expand_private(start_mod: str) -> set[str]:
        if max_transitive_depth is not None and max_transitive_depth < 1:
            return set()
        cached = private_closure_cache.get(start_mod)
        if cached is not None:
            return cached
        visited: set[str] = set()
        queue: deque[tuple[str, int]] = deque((nxt, 1) for nxt in private_graph.get(start_mod, ()))
        while queue:
            cur, depth = queue.popleft()
            if cur in visited:
                continue
            if max_transitive_depth is not None and depth > max_transitive_depth:
                continue
            visited.add(cur)
            next_depth = depth + 1
            if max_transitive_depth is not None and next_depth > max_transitive_depth:
                continue
            for nxt in private_graph.get(cur, ()):
                if nxt not in visited and nxt != start_mod:
                    queue.append((nxt, next_depth))
        private_closure_cache[start_mod] = visited
        return visited

    # Step 4: Link test files to production modules
    prod_links: dict[str, list[TestLink]] = defaultdict(list)
    prod_link_seen: dict[str, set[tuple[str, ReachabilityLevel]]] = defaultdict(set)

    direct_import_links = 0
    facade_links = 0
    dynamic_importlib_links = 0
    component_mirror_links = 0
    scoped_mirror_links = 0
    pytester_test_files = 0
    unlinked_test_files = 0
    harness_paradigms: set[str] = set()

    def add_link(
        prod_path: str,
        test_path: str,
        reason: ReachabilityLevel,
        imported_module: str | None = None,
        via_facade: str | None = None,
    ) -> bool:
        nonlocal direct_import_links, facade_links, dynamic_importlib_links
        nonlocal component_mirror_links, scoped_mirror_links
        key = (test_path, reason)
        if key in prod_link_seen[prod_path]:
            return False
        prod_link_seen[prod_path].add(key)
        prod_links[prod_path].append(
            TestLink(
                test_path=test_path,
                reason=reason,
                imported_module=imported_module,
                via_facade=via_facade,
            )
        )
        if reason == "direct_import":
            direct_import_links += 1
        elif reason == "facade_reexport":
            facade_links += 1
        elif reason == "dynamic_importlib":
            dynamic_importlib_links += 1
        elif reason == "component_mirror":
            component_mirror_links += 1
        elif reason == "scoped_mirror":
            scoped_mirror_links += 1
        return True

    # Pre-index all module names for prefix matching (`docs_src.*` etc.)
    all_known_modules = sorted(module_to_paths.keys())

    # Identify top-level production packages (for pytester harness attribution)
    top_prod_packages: set[str] = {
        d.top_package
        for d in discovered.values()
        if d.role == "production" and d.top_package
    }

    for disc in discovered.values():
        if disc.role != "test":
            continue

        test_rel = disc.rel_path
        linked_any = False

        # 4a. Static AST imports + `from pkg import submod` + transitive `__init__.py` facades
        for mod_str, names, is_star in disc.imports:
            # Handle `from pkg import submod` first!
            if names:
                for name in names:
                    submod = f"{mod_str}.{name}"
                    if submod in module_to_paths:
                        for target_p in module_to_paths[submod]:
                            if add_link(target_p, test_rel, "direct_import", imported_module=submod):
                                linked_any = True
                        for fac_mod in expand_facade(submod):
                            for target_p in module_to_paths.get(fac_mod, ()):
                                if add_link(
                                    target_p,
                                    test_rel,
                                    "facade_reexport",
                                    imported_module=submod,
                                    via_facade=submod,
                                ):
                                    linked_any = True
                    elif max_transitive_depth is None or max_transitive_depth >= 1:
                        # Check facade symbol re-export (`from httpx import Client` -> `httpx._client`)
                        sym_targets = symbol_graph.get((mod_str, name))
                        if sym_targets:
                            for sym_mod in sym_targets:
                                for target_p in module_to_paths.get(sym_mod, ()):
                                    if add_link(
                                        target_p,
                                        test_rel,
                                        "facade_reexport",
                                        imported_module=f"{mod_str}.{name}",
                                        via_facade=mod_str,
                                    ):
                                        linked_any = True
                                for nested in expand_facade(sym_mod, initial_depth=2):
                                    for target_p in module_to_paths.get(nested, ()):
                                        if add_link(
                                            target_p,
                                            test_rel,
                                            "facade_reexport",
                                            imported_module=f"{mod_str}.{name}",
                                            via_facade=mod_str,
                                        ):
                                            linked_any = True

            # Resolve `mod_str` itself (and parent package if `mod_str` is an attribute/submodule)
            resolved_mod: str | None = None
            if mod_str in module_to_paths:
                resolved_mod = mod_str
            else:
                # Walk up dotted segments to find deepest matching module
                parts = mod_str.split(".")
                for cut in range(len(parts) - 1, 0, -1):
                    cand = ".".join(parts[:cut])
                    if cand in module_to_paths:
                        resolved_mod = cand
                        break

            if resolved_mod is not None:
                for target_p in module_to_paths[resolved_mod]:
                    if add_link(target_p, test_rel, "direct_import", imported_module=resolved_mod):
                        linked_any = True
                # If bare `import pkg` or `from pkg import *`, traverse entire facade re-export graph
                if not names or is_star:
                    for fac_mod in expand_facade(resolved_mod):
                        for target_p in module_to_paths.get(fac_mod, ()):
                            if add_link(
                                target_p,
                                test_rel,
                                "facade_reexport",
                                imported_module=resolved_mod,
                                via_facade=resolved_mod,
                            ):
                                linked_any = True
                else:
                    # Also traverse top-level private helpers imported by `resolved_mod`
                    for priv_mod in expand_private(resolved_mod):
                        for target_p in module_to_paths.get(priv_mod, ()):
                            if add_link(
                                target_p,
                                test_rel,
                                "facade_reexport",
                                imported_module=resolved_mod,
                                via_facade=resolved_mod,
                            ):
                                linked_any = True

        # 4b. Dynamic `importlib.import_module(...)` links
        if disc.importlib_targets or disc.importlib_prefixes:
            harness_paradigms.add("importlib_dynamic")
            for lit in disc.importlib_targets:
                if lit in module_to_paths:
                    for target_p in module_to_paths[lit]:
                        if add_link(target_p, test_rel, "dynamic_importlib", imported_module=lit):
                            linked_any = True
            for pref in disc.importlib_prefixes:
                for mod in all_known_modules:
                    if mod.startswith(pref):
                        for target_p in module_to_paths[mod]:
                            if add_link(target_p, test_rel, "dynamic_importlib", imported_module=mod):
                                linked_any = True

        # 4c. Component-mirror harness (`home-assistant/core` strict same-component linking!)
        comp_info = _detect_component_subtree(test_rel)
        if comp_info is not None and comp_info[0] == "test":
            comp_name = comp_info[1]
            if disc.uses_component_setup:
                harness_paradigms.add("component_mirror_async_setup")
            if comp_name in component_prod_paths:
                for target_p in component_prod_paths[comp_name]:
                    if add_link(
                        target_p,
                        test_rel,
                        "component_mirror",
                        imported_module=f"components.{comp_name}",
                    ):
                        linked_any = True
        else:
            # Only attribute explicit `async_setup_component(hass, "<comp>", ...)` calls
            # when the test is NOT already scoped to a specific `tests/components/<other>/`
            # subtree (avoiding cross-component prerequisite links like `http`/`recorder`).
            for comp_name in disc.setup_component_names:
                harness_paradigms.add("component_mirror_async_setup")
                if comp_name in component_prod_paths:
                    for target_p in component_prod_paths[comp_name]:
                        if add_link(
                            target_p,
                            test_rel,
                            "component_mirror",
                            imported_module=f"components.{comp_name}",
                        ):
                            linked_any = True

        # 4d. `pytester` / `testdir` harness (`pytest` tests running subprocess pytest!)
        if disc.uses_pytester:
            pytester_test_files += 1
            harness_paradigms.add("pytester")
            linked_any = True

        # 4e. Strictly scoped directory-mirror matching (NEVER global cross-component stem matching!)
        if comp_info is None:
            mirror_key = _test_mirror_key(test_rel)
            if mirror_key is not None:
                subdirs, target_stem = mirror_key
                if subdirs:
                    matched_prods = scoped_prod_index.get((subdirs, target_stem), set())
                    for target_p in matched_prods:
                        if add_link(target_p, test_rel, "scoped_mirror"):
                            linked_any = True
                elif len(top_prod_packages) <= 3:
                    matched_prods = top_level_pkg_prod_index.get(target_stem, set())
                    if len(matched_prods) == 1:
                        for target_p in matched_prods:
                            if add_link(target_p, test_rel, "scoped_mirror"):
                                linked_any = True

        if not linked_any:
            unlinked_test_files += 1

    # Step 5: Build ReachabilityInfo per production file
    reachability_map: dict[str, ReachabilityInfo] = {}
    for rel, disc in discovered.items():
        if disc.role != "production":
            continue
        links = tuple(
            sorted(
                prod_links.get(rel, ()),
                key=lambda lk: (-_REACHABILITY_RANK[lk.reason], lk.test_path),
            )
        )
        if links:
            best_level = links[0].reason
            reached = True
        else:
            best_level = "unreached"
            reached = False

        file_harnesses: list[str] = []
        reasons_present = {lk.reason for lk in links}
        if "dynamic_importlib" in reasons_present:
            file_harnesses.append("importlib_dynamic")
        if "component_mirror" in reasons_present:
            file_harnesses.append("component_mirror_async_setup")
        if "pytester_harness" in reasons_present:
            file_harnesses.append("pytester")

        reachability_map[rel] = ReachabilityInfo(
            level=best_level,
            reached=reached,
            linked_tests=links,
            harness_paradigms=tuple(sorted(file_harnesses)),
            module_name=disc.module_name,
        )

    diagnostics = AnalysisDiagnostics(
        harness_paradigms=tuple(sorted(harness_paradigms)),
        facade_links=facade_links,
        direct_import_links=direct_import_links,
        dynamic_importlib_links=dynamic_importlib_links,
        component_mirror_links=component_mirror_links,
        pytester_test_files=pytester_test_files,
        scoped_mirror_links=scoped_mirror_links,
        unlinked_test_files=unlinked_test_files,
        package_roots=tuple(src_roots),
        unreadable_files=tuple(sorted(unreadable_files)),
    )

    return RepoReachabilityResult(
        files=discovered,
        reachability=reachability_map,
        diagnostics=diagnostics,
    )


def compute_static_reachability(
    prod_texts: Mapping[str, str],
    test_texts: Mapping[str, str],
    *,
    max_transitive_depth: int = 3,
) -> dict[str, ReachabilityInfo]:
    """Compute AST static reachability purely in memory from caller-supplied file texts.

    Ideal for consumers that run their own centralized gitignore, exclusion, and symlink
    file walker (such as ``enaible-analyzers``). Performs zero filesystem I/O.

    Args:
        prod_texts: Mapping of repo-relative POSIX paths to Python production source text.
        test_texts: Mapping of repo-relative POSIX paths to Python test source text.
        max_transitive_depth: Maximum transitive hops across ``__init__.py`` re-export
            facades and top-level private helpers (default ``3``; ``0`` disables transitive
            re-export expansion).

    Returns:
        Mapping of normalized production file paths to ``ReachabilityInfo`` records.
    """
    if max_transitive_depth < 0:
        raise ValueError("max_transitive_depth must be >= 0")

    norm_prod = {_normalize_rel_posix(k): v for k, v in prod_texts.items()}
    norm_test = {_normalize_rel_posix(k): v for k, v in test_texts.items()}
    all_paths = sorted(set(norm_prod) | set(norm_test))
    src_roots = _find_src_roots(all_paths)

    discovered: dict[str, DiscoveredFile] = {}
    unreadable_files: list[str] = []

    for rel in sorted(norm_prod):
        text = norm_prod[rel]
        sroot = _inside_src_root(rel, src_roots)
        mod_name, top_pkg = _compute_module_name(rel, sroot)
        disc = DiscoveredFile(
            rel_path=rel,
            abs_path=Path(rel),
            role="production",
            classification_reason="caller_supplied_production",
            module_name=mod_name,
            package_root=sroot,
            top_package=top_pkg,
        )
        if rel.endswith(".pyi"):
            disc.is_non_executable = True
            disc.non_executable_reason = "type_stub_pyi"
        else:
            try:
                tree = ast.parse(text, filename=rel)
                _inspect_ast(disc, tree)
            except (SyntaxError, ValueError):
                disc.unreadable = True
                unreadable_files.append(rel)
        discovered[rel] = disc

    for rel in sorted(norm_test):
        if rel in discovered:
            continue
        text = norm_test[rel]
        sroot = _inside_src_root(rel, src_roots)
        mod_name, top_pkg = _compute_module_name(rel, sroot)
        disc = DiscoveredFile(
            rel_path=rel,
            abs_path=Path(rel),
            role="test",
            classification_reason="caller_supplied_test",
            module_name=mod_name,
            package_root=sroot,
            top_package=top_pkg,
        )
        if not rel.endswith(".pyi"):
            try:
                tree = ast.parse(text, filename=rel)
                _inspect_ast(disc, tree)
            except (SyntaxError, ValueError):
                disc.unreadable = True
                unreadable_files.append(rel)
        discovered[rel] = disc

    result = _build_reachability_result(
        discovered,
        src_roots,
        unreadable_files,
        max_transitive_depth=max_transitive_depth,
    )
    return result.reachability


def analyze_repository_reachability(
    repo_root: Path | str,
    *,
    max_transitive_depth: int | None = None,
) -> RepoReachabilityResult:
    """Scan Python files strictly contained within ``repo_root`` and compute AST reachability.

    Skips hidden directories, symlinked directories, symlinked files, and any file
    resolving outside ``repo_root``.
    """
    root = Path(repo_root).resolve()

    # Step 1: Discover all contained, non-symlink .py and .pyi files via os.walk.
    # Skip hidden dot-directories (e.g. .git, .venv, .cache/uv, .agents):
    # Python package names cannot start with `.`.
    rel_to_resolved: dict[str, Path] = {}
    seen_real: set[Path] = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur = Path(dirpath)
        dirnames[:] = [
            d
            for d in dirnames
            if not d.startswith(".")
            and d not in SKIP_DIRS
            and not d.endswith(".egg-info")
            and not (cur / d).is_symlink()
        ]
        rel_dir = os.path.relpath(dirpath, root)
        prefix = "" if rel_dir == "." else rel_dir.replace(os.sep, "/") + "/"
        for fname in filenames:
            if not (fname.endswith(".py") or fname.endswith(".pyi")):
                continue
            cand = cur / fname
            if cand.is_symlink():
                continue
            try:
                resolved = cand.resolve(strict=True)
            except OSError:
                continue
            if not resolved.is_file() or not resolved.is_relative_to(root):
                continue
            if resolved in seen_real:
                continue
            seen_real.add(resolved)
            rel_to_resolved[prefix + fname] = resolved

    rel_paths = sorted(rel_to_resolved)
    src_roots = _find_src_roots(rel_paths)

    # Step 2: Parse every contained Python file with stdlib `ast.parse`
    discovered: dict[str, DiscoveredFile] = {}
    unreadable_files: list[str] = []

    for rel in rel_paths:
        abs_p = rel_to_resolved[rel]
        sroot = _inside_src_root(rel, src_roots)
        role, reason = _classify_file_role(rel, sroot)
        mod_name, top_pkg = _compute_module_name(rel, sroot)

        disc = DiscoveredFile(
            rel_path=rel,
            abs_path=abs_p,
            role=role,
            classification_reason=reason,
            module_name=mod_name,
            package_root=sroot,
            top_package=top_pkg,
        )

        if not rel.endswith(".pyi"):
            try:
                text = abs_p.read_text(encoding="utf-8", errors="replace")
                tree = ast.parse(text, filename=rel)
                _inspect_ast(disc, tree)
            except (OSError, SyntaxError, ValueError):
                disc.unreadable = True
                unreadable_files.append(rel)

            # Re-classify test helper files inside tests/ that actually contain test functions
            if disc.role == "test_helper" and disc.has_test_defs and not rel.endswith("conftest.py"):
                disc.role = "test"
                disc.classification_reason = "test_file_with_defs"
        else:
            disc.is_non_executable = True
            disc.non_executable_reason = "type_stub_pyi"

        discovered[rel] = disc

    return _build_reachability_result(
        discovered,
        src_roots,
        unreadable_files,
        max_transitive_depth=max_transitive_depth,
    )
