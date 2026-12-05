"""Command-line interface for lise-ontology (entry point lise_ontology.cli:main)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence


def build_parser() -> argparse.ArgumentParser:
    """The parser the entry point uses; the build command lands in task 4."""
    parser = argparse.ArgumentParser(prog="lise-ontology")
    parser.add_argument("--version", action="version", version="lise-ontology 0.1.0")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI; return the process exit code."""
    build_parser().parse_args(argv)
    return 0
