"""Command-line interface for lise-ontology (entry point lise_ontology.cli:main)."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from lise.models import ValidationError
from lise_ontology import __version__
from lise_ontology.builder import build_ontology
from lise_ontology.grounder import OntologyGrounder


def _cmd_build(args: argparse.Namespace) -> int:
    """Build the index from local dumps."""
    report = build_ontology(args.sources, args.out)
    if args.json:
        print(
            json.dumps(
                {
                    "path": str(report.path),
                    "terms": report.terms,
                    "curies": report.curies,
                    "ontologies": list(report.ontologies),
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0
    print(
        f"{report.path}: {report.terms} form rows, {report.curies} CURIEs,"
        f" ontologies {', '.join(report.ontologies) or 'none'}"
    )
    return 0


def _cmd_ground(args: argparse.Namespace) -> int:
    """Resolve one name against a built index."""
    abbrevs = {}
    for item in args.abbrev or ():
        short, _, long = item.partition("=")
        if not short or not long:
            print(f"--abbrev needs SHORT=LONG, got {item!r}", file=__import__("sys").stderr)
            return 2
        abbrevs[short] = long
    with OntologyGrounder(args.db) as grounder:
        result = grounder.ground(
            args.name,
            entity_type=args.entity_type,
            organism_hint=args.organism,
            local_abbrevs=abbrevs or None,
        )
    if args.json:
        print(
            json.dumps(
                {
                    "status": result.status,
                    "curie": result.curie,
                    "label": result.label,
                    "ontology": result.ontology,
                    "candidates": list(result.candidates),
                },
                indent=2,
                sort_keys=True,
            )
        )
    elif result.status == "matched":
        print(f"{result.curie}  {result.label}  ({result.ontology})")
    elif result.status == "ambiguous":
        print(f"ambiguous: {', '.join(result.candidates)}")
    else:
        print("unmatched")
    return 0 if result.status == "matched" else 1


def build_parser() -> argparse.ArgumentParser:
    """Build the lise-ontology parser."""
    parser = argparse.ArgumentParser(
        prog="lise-ontology", description="Local offline ontology grounding"
    )
    parser.add_argument("--version", action="version", version=f"lise-ontology {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    build = commands.add_parser("build", help="build ontology.db from local dumps")
    build.add_argument("sources", nargs="+", type=Path)
    build.add_argument("--out", required=True, type=Path)
    build.add_argument("--json", action="store_true")
    build.set_defaults(handler=_cmd_build)

    ground = commands.add_parser("ground", help="resolve one name against an index")
    ground.add_argument("--db", required=True, type=Path)
    ground.add_argument("name")
    ground.add_argument("--entity-type", dest="entity_type")
    ground.add_argument("--organism")
    ground.add_argument("--abbrev", action="append", help="SHORT=LONG, repeatable")
    ground.add_argument("--json", action="store_true")
    ground.set_defaults(handler=_cmd_ground)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse argv, run the selected command and return its exit code."""
    args = build_parser().parse_args(argv)
    handler = args.handler
    try:
        return int(handler(args))
    except ValidationError as exc:
        print(f"lise-ontology: {exc}", file=__import__("sys").stderr)
        return 2
