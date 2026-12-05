"""Command-line interface for lise-swarm (entry point lise_swarm.cli:main)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from lise.artifacts import FileArtifactStore, InMemoryArtifactStore
from lise.kernel import SqliteKernel
from lise.models import ValidationError
from lise_lake.retriever import LakeRetriever
from lise_lake.store import LakeStore
from lise_swarm.engine import ResearchSwarm
from lise_swarm.models import ResearchQuery
from lise_swarm.planner import QueryPlanner

__all__ = ["build_parser", "main"]


def _query(args: argparse.Namespace) -> ResearchQuery:
    return ResearchQuery(
        question=args.question,
        domain=args.domain,
        year_from=args.year_from,
        year_to=args.year_to,
        max_abstracts=args.max_abstracts,
        max_fulltexts=args.max_fulltexts,
        token_budget=args.token_budget,
    )


def _cmd_plan(args: argparse.Namespace) -> int:
    plan = QueryPlanner().build(_query(args))
    from lise_swarm.models import plan_to_dict

    print(json.dumps(plan_to_dict(plan), indent=2, sort_keys=True))
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    if args.db is None:
        print("run needs --db", file=sys.stderr)
        return 2
    artifacts = (
        FileArtifactStore(args.artifacts) if args.artifacts is not None else InMemoryArtifactStore()
    )
    lake = LakeStore(args.lake) if args.lake is not None else None
    with SqliteKernel(args.db) as kernel:
        swarm = ResearchSwarm(
            kernel,
            artifacts,
            retriever=LakeRetriever(lake) if lake is not None else None,
            session_id=args.session,
        )
        result = asyncio.run(swarm.run(_query(args)))
    if lake is not None:
        lake.close()
    print(json.dumps(result.as_dict(), indent=2, sort_keys=True))
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    if args.db is None:
        print("replay needs --db", file=sys.stderr)
        return 2
    with SqliteKernel(args.db) as kernel:
        swarm = ResearchSwarm(kernel, InMemoryArtifactStore())
        result = swarm.replay(args.run_id)
    print(json.dumps(result.as_dict(), indent=2, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lise-swarm", description="Stigmergic research swarm")
    commands = parser.add_subparsers(dest="command", required=True)

    def query_options(command: argparse.ArgumentParser) -> None:
        command.add_argument("--question", required=True)
        command.add_argument("--domain", default="biomed")
        command.add_argument("--year-from", type=int, dest="year_from")
        command.add_argument("--year-to", type=int, dest="year_to")
        command.add_argument("--max-abstracts", type=int, default=300, dest="max_abstracts")
        command.add_argument("--max-fulltexts", type=int, default=40, dest="max_fulltexts")
        command.add_argument("--token-budget", type=int, default=500_000, dest="token_budget")

    plan = commands.add_parser("plan", help="print the deterministic plan for a question")
    query_options(plan)
    plan.set_defaults(handler=_cmd_plan)

    run = commands.add_parser("run", help="plan, pool and (with a lake) persist a run")
    query_options(run)
    run.add_argument("--db", type=Path)
    run.add_argument("--lake", type=Path, help="lake DB for the pool")
    run.add_argument("--artifacts", type=Path)
    run.add_argument("--session", default="swarm")
    run.set_defaults(handler=_cmd_run)

    replay = commands.add_parser("replay", help="rebuild a stored run from its manifest")
    replay.add_argument("--db", type=Path)
    replay.add_argument("--run-id", required=True, dest="run_id")
    replay.set_defaults(handler=_cmd_replay)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler = args.handler
    try:
        return int(handler(args))
    except ValidationError as exc:
        print(f"lise-swarm: {exc}", file=sys.stderr)
        return 2
