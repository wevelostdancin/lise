"""Fail when CONTRACT.md drifts from the code it documents.

Only fenced code blocks are scanned for schema declarations: prose mentions old
versions on purpose. A `## Schema vN` section is historical and may keep them;
other components mark their own schema with `contract:schema-other`.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_RE = re.compile(r'^__version__\s*=\s*["\']([^"\']+)["\']', re.M)
KERNEL_SCHEMA_RE = re.compile(r"^SCHEMA_VERSION\s*=\s*(\d+)\b", re.M)
CONTRACT_VERSION_RE = re.compile(r"^Версия контракта:\s*\*\*([^*]+)\*\*", re.M)
DECL_RE = re.compile(r"(?<![\w])SCHEMA_VERSION\s*=\s*(\d+)\b")
HISTORICAL_RE = re.compile(r"^##\s+Schema\s+v\d+\b")
CANONICAL_SECTION = "## lise.kernel"
OTHER_MARKER = "contract:schema-other"


def code_constants() -> tuple[str, int]:
    init = (ROOT / "src/lise/__init__.py").read_text(encoding="utf-8")
    kernel = (ROOT / "src/lise/kernel.py").read_text(encoding="utf-8")
    version = VERSION_RE.search(init)
    schema = KERNEL_SCHEMA_RE.search(kernel)
    if version is None or schema is None:
        raise ValueError("cannot read __version__ / SCHEMA_VERSION from source")
    return version.group(1), int(schema.group(1))


def check(contract: Path, version: str, schema_version: int) -> list[str]:
    lines = contract.read_text(encoding="utf-8").splitlines()
    problems: list[str] = []

    head = "\n".join(lines[:10])
    declared_version = CONTRACT_VERSION_RE.search(head)
    if declared_version is None:
        problems.append("contract version line not found at the top of CONTRACT.md")
    elif declared_version.group(1) != version:
        problems.append(
            f"CONTRACT.md says version {declared_version.group(1)}, lise.__version__ is {version}"
        )

    section = ""
    fence = ""
    canonical: list[int] = []
    for lineno, line in enumerate(lines, 1):
        stripped = line.strip()
        if not fence:
            if stripped.startswith("## ") and not stripped.startswith("### "):
                section = stripped
            if stripped.startswith(("```", "~~~")):
                fence = stripped[0]
            continue
        if stripped.startswith(fence * 3):
            fence = ""
            continue
        for match in DECL_RE.finditer(line):
            if OTHER_MARKER in line or HISTORICAL_RE.match(section):
                continue
            value = int(match.group(1))
            if section == CANONICAL_SECTION:
                canonical.append(value)
            if value != schema_version:
                problems.append(
                    f"line {lineno}: SCHEMA_VERSION = {value}, expected {schema_version} "
                    f"(section {section or 'preamble'})"
                )

    if len(canonical) != 1:
        problems.append(
            f"expected exactly one SCHEMA_VERSION in {CANONICAL_SECTION!r}, found {len(canonical)}"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) > 1:
        print("usage: check_contract.py [path/to/CONTRACT.md]", file=sys.stderr)
        return 2
    contract = Path(args[0]) if args else ROOT / "CONTRACT.md"
    try:
        version, schema_version = code_constants()
        problems = check(contract, version, schema_version)
    except (OSError, ValueError) as exc:
        print(f"cannot verify CONTRACT.md: {exc}", file=sys.stderr)
        return 1
    if problems:
        print("CONTRACT.md is out of sync:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print(f"CONTRACT.md in sync: version {version}, SCHEMA_VERSION = {schema_version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
