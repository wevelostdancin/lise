"""Render the measured numbers of bench/SCORECARD.md from JSON receipts.

The scorecard used to be hand-copied from receipts, so it could drift.  This
script owns one generated block: every row names its receipt and the JSON
pointer inside it.  --check fails when the file and the receipts disagree.

Usage:
  uv run python bench/build_scorecard.py --check
  uv run python bench/build_scorecard.py --write
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SPEC = Path(__file__).resolve().parent / "scorecard_rows.json"
TARGET = Path(__file__).resolve().parent / "SCORECARD.md"
START = "<!-- GENERATED:scorecard -->"
END = "<!-- /GENERATED -->"


class ScorecardError(RuntimeError):
    """A row points at a missing receipt or a missing value."""


def resolve(payload: Any, pointer: str) -> Any:
    current = payload
    for part in pointer.split("."):
        if isinstance(current, dict):
            if part not in current:
                raise ScorecardError(f"pointer {pointer!r}: no key {part!r}")
            current = current[part]
        elif isinstance(current, list):
            current = current[int(part)]
        else:
            raise ScorecardError(f"pointer {pointer!r}: cannot descend into {type(current).__name__}")
    return current


def number(value: Any) -> str:
    if isinstance(value, int):
        return str(value)
    value = float(value)
    if abs(value - int(value)) < 1e-12:
        return f"{int(value)}.0"
    if abs(value) >= 100:
        return f"{value:.1f}"
    return f"{round(value, 3)}"


def render_value(row: dict[str, Any], values: dict[str, Any]) -> str:
    fmt = row["format"]
    if fmt == "percent":
        return f"{values['v'] * 100:.1f}%"
    if fmt == "int":
        return str(int(round(values["v"])))
    if fmt == "number":
        return number(values["v"])
    if fmt == "seconds":
        return f"{values['v']:.3f} с"
    if fmt == "x":
        return f"x{values['v']:.0f}"
    if fmt == "mib":
        return f"{values['v']:.1f} MiB"
    if fmt == "ratio":
        return f"{int(values['a'])}/{int(values['b'])}"
    if fmt == "recall_ratio":
        gold = int(values["gold"])
        found = round(float(values["recall"]) * gold)
        return f"{found}/{gold}"
    if fmt == "ratio3":
        return (f"{int(values['a'])}/{int(values['q'])} vs "
                f"{int(values['b'])}/{int(values['q'])}")
    if fmt == "pairs":
        return f"{int(values['papers'])} статей / {int(values['claims'])} claim'ов"
    raise ScorecardError(f"unknown format {fmt!r}")


def render(spec: dict[str, Any]) -> str:
    lines = [
        START,
        "| метрика | значение | источник | оговорка |",
        "|---|---|---|---|",
    ]
    for row in spec["rows"]:
        source = Path(row["source"])
        try:
            payload = json.loads((ROOT / source).read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ScorecardError(f"{row['label']}: receipt {source} is missing") from exc
        values = {name: resolve(payload, pointer) for name, pointer in row["fields"].items()}
        value = render_value(row, values)
        note = row.get("note", "")
        lines.append(f"| {row['label']} | {value} | {source.name} | {note} |")
    lines.append(END)
    return "\n".join(lines)


def generated_block(text: str) -> str:
    start = text.find(START)
    end = text.find(END)
    if start < 0 or end < 0 or end < start:
        raise ScorecardError("SCORECARD.md has no generated block markers")
    return text[start:end + len(END)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the file differs from the receipts")
    parser.add_argument("--write", action="store_true", help="rewrite the generated block")
    args = parser.parse_args(argv)
    if args.check == args.write:
        parser.error("pass exactly one of --check or --write")

    spec = json.loads(SPEC.read_text(encoding="utf-8"))
    block = render(spec)
    text = TARGET.read_text(encoding="utf-8")
    current = generated_block(text)

    if args.write:
        TARGET.write_text(text.replace(current, block), encoding="utf-8")
        print(f"scorecard: wrote {len(spec['rows'])} rows")
        return 0

    if current != block:
        print("scorecard: generated block differs from the receipts", file=sys.stderr)
        print("expected:\n" + block, file=sys.stderr)
        return 1
    print(f"scorecard: ok ({len(spec['rows'])} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
