"""Architecture boundaries: the core stays independent, packages stay apart.

The rule the AST test enforces is the one AGENTS.md states in prose: `lise` is a
standalone package its host depends on, not the other way round, and the
optional packages do not reach into each other. A prose rule drifts; this test
reads the imports and fails on the first stray edge.
"""

from __future__ import annotations

import ast
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STDLIB = frozenset(sys.stdlib_module_names)


def _top_level(module: str) -> str:
    return module.split(".", 1)[0]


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

    Allowed: the standard library, and the unit itself. `lise` additionally may
    import nothing else. A package may import `lise`; it may not import another
    top-level `lise_*` package. `loom` is never allowed for anyone.
    """
    allowed = STDLIB | {unit}
    if unit != "lise":
        allowed = allowed | {"lise"}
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


def test_ontology_package_exists_and_imports_cleanly() -> None:
    source = ROOT / "packages" / "lise-ontology" / "src"
    package = source / "lise_ontology" / "__init__.py"
    assert package.is_file(), f"missing package: {package}"
    assert scan_violations(source, "lise_ontology") == []
    manifest = tomllib.loads(
        (ROOT / "packages" / "lise-ontology" / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert manifest["project"]["scripts"]["lise-ontology"] == "lise_ontology.cli:main"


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


def test_relative_imports_are_not_boundary_crossings(tmp_path: Path) -> None:
    _write(tmp_path, "lise_ontology/relative.py", "from . import schema\n")
    assert scan_violations(tmp_path, "lise_ontology") == []
