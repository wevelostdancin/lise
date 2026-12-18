"""Architecture boundaries: the core stays independent, packages stay apart.

The rule the AST test enforces is the one AGENTS.md states in prose: `lise` is a
standalone package its host depends on, not the other way round, and the
optional packages do not reach into each other. A prose rule drifts; this test
reads the imports and fails on the first stray edge.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STDLIB = frozenset(sys.stdlib_module_names)
#: Declared package dependencies: lake sits on the ontology substrate, swarm on
#: both. The core imports no package; an undeclared package may import only
#: lise until this table is extended.
_PACKAGE_DEPS: dict[str, set[str]] = {
    "lise_ontology": {"lise"},
    "lise_lake": {"lise", "lise_ontology"},
    "lise_swarm": {"lise", "lise_ontology", "lise_lake"},
    # The bio bus sits at the substrate level: literature + open DB records.
    "lise_bio": {"lise"},
    # The agentic layer sits directly on the core and wraps its services as
    # MCP tools; it never reaches into the deterministic swarm or the web app.
    "lise_agents": {"lise"},
    # The web server is the top of the DAG: it may read the swarm result and
    # the bio bus, but the substrate never reaches up into HTTP or the UI.
    "lise_web": {"lise", "lise_ontology", "lise_lake", "lise_swarm", "lise_bio"},
}


#: Every workspace unit; a package declares these as dependencies too, but the
#: layer table, not the declaration, decides which of them it may import.
_WORKSPACE_UNITS = frozenset(
    {"lise", "lise_ontology", "lise_lake", "lise_swarm", "lise_bio", "lise_web", "lise_agents"}
)
_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _top_level(module: str) -> str:
    return module.split(".", 1)[0]


def declared_third_party(package_root: Path) -> set[str]:
    """Top-level module names a package's own pyproject declares as dependencies.

    A server package legitimately needs a web framework, a parser or a database
    driver; the boundary that matters is that every such import is declared in
    that package's own metadata and that no package reaches into another
    workspace layer it is not listed on. Workspace names are excluded here so a
    pyproject entry cannot grant a layer it does not have.
    """
    pyproject = package_root / "pyproject.toml"
    if not pyproject.is_file():
        return set()
    config = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    requirements = config.get("project", {}).get("dependencies") or ()
    names: set[str] = set()
    for requirement in requirements:
        if not isinstance(requirement, str):
            continue
        match = _REQUIREMENT_NAME.match(requirement)
        if match is None:
            continue
        name = match.group(1).lower().replace("-", "_")
        if name not in _WORKSPACE_UNITS:
            names.add(name)
    return names


def imported_modules(path: Path) -> list[str]:
    """Every absolute module name one source file imports."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
    return names


def scan_violations(source_root: Path, unit: str) -> list[str]:
    """Return one line per import that crosses a boundary of `unit`.

    Allowed: the standard library and the unit itself; a package may also import
    the layers declared for it in _PACKAGE_DEPS (the shared ontology substrate
    and, above it, the lake). `loom` is never allowed for anyone, and the core
    imports no package at all.
    """
    allowed = STDLIB | {unit}
    if unit != "lise":
        # Packages form a declared DAG over the shared ontology substrate; a
        # package may only import what its layer is listed to depend on, plus
        # the third-party libraries its own pyproject declares.
        allowed = allowed | _PACKAGE_DEPS.get(unit, {"lise"})
        allowed = allowed | declared_third_party(source_root.parent)
    violations: list[str] = []
    for path in sorted(source_root.rglob("*.py")):
        for module in imported_modules(path):
            top = _top_level(module)
            if top in allowed:
                continue
            violations.append(f"{path.relative_to(source_root)}: imports {module}")
    return violations


def test_core_does_not_import_packages() -> None:
    assert scan_violations(ROOT / "src", "lise") == []


def test_workspace_lists_the_packages() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    members = config["tool"]["uv"]["workspace"]["members"]
    assert "packages/*" in members


def _package_sources(root: Path) -> list[Path]:
    """Every workspace package source root, discovered rather than named."""
    return sorted((root / "packages").glob("*/src"))


def _unit(source: Path) -> str:
    """The importable top-level name inside one package source root."""
    modules = [
        entry.name
        for entry in source.iterdir()
        if entry.is_dir() and not entry.name.startswith(("__", "."))
    ]
    if not modules:
        # A flat layout (src/module.py) names the package after its directory.
        return source.parent.parent.name.replace("-", "_")
    assert len(modules) == 1, f"expected one package in {source}, got {modules}"
    return modules[0]


def test_every_workspace_package_imports_cleanly() -> None:
    packages = _package_sources(ROOT)
    assert packages, "the workspace has no packages to check"
    for source in packages:
        assert scan_violations(source, _unit(source)) == [], source
    manifest = tomllib.loads(
        (ROOT / "packages" / "lise-ontology" / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert manifest["project"]["scripts"]["lise-ontology"] == "lise_ontology.cli:main"


def test_a_new_package_is_checked_too(tmp_path: Path) -> None:
    packages = tmp_path / "packages"
    _write(packages, "lise_foo/src/lise_foo/x.py", "import loom.client\n")
    sources = _package_sources(tmp_path)
    assert [_unit(source) for source in sources] == ["lise_foo"]
    assert scan_violations(sources[0], _unit(sources[0])) == ["lise_foo/x.py: imports loom.client"]


def _write(root: Path, relative: str, body: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def test_scanner_catches_each_forbidden_edge(tmp_path: Path) -> None:
    core = tmp_path / "core"
    _write(core, "lise/bad_package.py", "import lise_ontology\n")
    _write(core, "lise/bad_third_party.py", "import requests\n")
    assert scan_violations(core, "lise") == [
        "lise/bad_package.py: imports lise_ontology",
        "lise/bad_third_party.py: imports requests",
    ]
    packages = tmp_path / "packages"
    _write(packages, "lise_ontology/ok.py", "import lise.matching\nimport json\n")
    _write(packages, "lise_ontology/bad.py", "from lise_lake import store\n")
    assert scan_violations(packages, "lise_ontology") == ["lise_ontology/bad.py: imports lise_lake"]
    _write(packages, "lise_ontology/loom.py", "import loom.client\n")
    assert "lise_ontology/loom.py: imports loom.client" in scan_violations(
        packages, "lise_ontology"
    )


def test_a_package_may_import_the_ontology_substrate(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "lise_lake/ok.py",
        "import lise.matching\nfrom lise_ontology.grounder import OntologyGrounder\n",
    )
    _write(tmp_path, "lise_ontology/bad.py", "import lise_lake.store\n")
    _write(tmp_path, "lise_swarm/ok.py", "import lise_lake.retriever\n")
    assert scan_violations(tmp_path / "lise_lake", "lise_lake") == []
    assert scan_violations(tmp_path / "lise_swarm", "lise_swarm") == []
    assert scan_violations(tmp_path / "lise_ontology", "lise_ontology") == [
        "bad.py: imports lise_lake.store"
    ]


def test_web_is_the_composition_root(tmp_path: Path) -> None:
    """The server wires every substrate layer; the substrate never imports it."""
    source = tmp_path / "lise_web"
    _write(
        source,
        "ok.py",
        "import lise_swarm.engine\nimport lise_bio.bus\n"
        "from lise_lake import store\nfrom lise_ontology import grounder\n",
    )
    _write(source, "bad.py", "import requests\n")
    assert scan_violations(source, "lise_web") == ["bad.py: imports requests"]


def test_declared_third_party_dependency_is_allowed(tmp_path: Path) -> None:
    """A server may import the framework it declares, and nothing it does not."""
    package = tmp_path / "lise-web"
    source = package / "src"
    _write(
        package,
        "pyproject.toml",
        '[project]\nname = "lise-web"\ndependencies = ["fastapi>=0.115", "lise-bio"]\n',
    )
    _write(source, "ok.py", "import fastapi\nfrom fastapi import FastAPI\n")
    _write(source, "bad.py", "import requests\n")
    assert scan_violations(source, "lise_web") == ["bad.py: imports requests"]


def test_declared_workspace_layer_still_needs_the_table(tmp_path: Path) -> None:
    """A pyproject dependency cannot grant a workspace layer the DAG denies."""
    package = tmp_path / "lise-lake"
    source = package / "src"
    _write(
        package,
        "pyproject.toml",
        '[project]\nname = "lise-lake"\ndependencies = ["lise-web"]\n',
    )
    _write(source, "bad.py", "import lise_web.app\n")
    assert scan_violations(source, "lise_lake") == ["bad.py: imports lise_web.app"]


def test_relative_imports_are_not_boundary_crossings(tmp_path: Path) -> None:
    _write(tmp_path, "lise_ontology/relative.py", "from . import schema\n")
    assert scan_violations(tmp_path, "lise_ontology") == []
