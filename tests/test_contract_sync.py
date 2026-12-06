"""CONTRACT.md must stay in sync with the code it documents."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from lise import __version__
from lise.kernel import SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "check_contract.py"
CONTRACT = ROOT / "CONTRACT.md"
CANONICAL_HEADING = "## lise.kernel"


def run_checker(contract: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), str(contract)],
        capture_output=True,
        text=True,
        check=False,
    )


def replace_canonical_schema(text: str, value: int) -> str:
    head, rest = text.split(CANONICAL_HEADING, 1)
    section, tail = rest.split("\n## ", 1)
    old = f"SCHEMA_VERSION = {SCHEMA_VERSION}"
    assert old in section
    return (
        head
        + CANONICAL_HEADING
        + section.replace(old, f"SCHEMA_VERSION = {value}", 1)
        + "\n## "
        + tail
    )


def test_committed_contract_is_in_sync() -> None:
    result = run_checker(CONTRACT)
    assert result.returncode == 0, result.stderr


def test_wrong_contract_version_fails(tmp_path: Path) -> None:
    text = CONTRACT.read_text(encoding="utf-8")
    old = f"Версия контракта: **{__version__}**"
    assert old in text
    bad = tmp_path / "CONTRACT.md"
    bad.write_text(text.replace(old, "Версия контракта: **9.9.9**", 1), encoding="utf-8")

    result = run_checker(bad)

    assert result.returncode == 1
    assert "9.9.9" in result.stderr
    assert __version__ in result.stderr


def test_stale_canonical_schema_version_fails(tmp_path: Path) -> None:
    bad = tmp_path / "CONTRACT.md"
    bad.write_text(
        replace_canonical_schema(CONTRACT.read_text(encoding="utf-8"), 7), encoding="utf-8"
    )

    result = run_checker(bad)

    assert result.returncode == 1
    assert "SCHEMA_VERSION" in result.stderr
    assert "7" in result.stderr


def test_stale_schema_outside_historical_sections_fails(tmp_path: Path) -> None:
    text = CONTRACT.read_text(encoding="utf-8")
    text += "\n## Другой модуль\n\n```python\nSCHEMA_VERSION = 1\n```\n"
    bad = tmp_path / "CONTRACT.md"
    bad.write_text(text, encoding="utf-8")

    result = run_checker(bad)

    assert result.returncode == 1
    assert "SCHEMA_VERSION" in result.stderr


def test_historical_schema_sections_keep_old_versions(tmp_path: Path) -> None:
    text = CONTRACT.read_text(encoding="utf-8")
    text += "\n## Schema v1: исторический раздел\n\n```python\nSCHEMA_VERSION = 1\n```\n"
    bad = tmp_path / "CONTRACT.md"
    bad.write_text(text, encoding="utf-8")

    assert run_checker(bad).returncode == 0


def test_marked_component_schema_is_allowed(tmp_path: Path) -> None:
    text = CONTRACT.read_text(encoding="utf-8")
    text += (
        "\n## Другой пакет\n\n```python\n"
        "SCHEMA_VERSION = 1  # contract:schema-other: other-package\n```\n"
    )
    bad = tmp_path / "CONTRACT.md"
    bad.write_text(text, encoding="utf-8")

    assert run_checker(bad).returncode == 0
