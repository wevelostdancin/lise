"""Command-line interface for lise-swarm (entry point lise_swarm.cli:main)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from lise.artifacts import FileArtifactStore, InMemoryArtifactStore
from lise.kernel import SqliteKernel
from lise.llm import DEFAULT_BASE_URL, LlmCache, LlmConfig, OpenAiCompatibleClient
from lise.models import ValidationError
from lise_lake.retriever import LakeRetriever
from lise_lake.store import LakeStore
from lise_ontology.grounder import OntologyGrounder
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


def _live_client(args: argparse.Namespace) -> tuple[OpenAiCompatibleClient | None, LlmCache | None]:
    """Build the one live client the extractor and the falsifier share."""
    if not args.model:
        return None, None
    key = os.environ.get(args.api_key_env, "")
    if not key:
        raise ValidationError(
            f"run with --model needs the API key in the {args.api_key_env} environment variable"
        )
    cache = LlmCache(args.llm_cache) if args.llm_cache is not None else None
    client = OpenAiCompatibleClient(
        LlmConfig(
            model=args.model,
            base_url=args.base_url,
            api_key=key,
            timeout=args.timeout,
            reasoning_effort=args.reasoning_effort,
        ),
        cache=cache,
    )
    return client, cache


def _cmd_run(args: argparse.Namespace) -> int:
    if args.db is None:
        print("run needs --db", file=sys.stderr)
        return 2
    artifacts = (
        FileArtifactStore(args.artifacts) if args.artifacts is not None else InMemoryArtifactStore()
    )
    lake = LakeStore(args.lake) if args.lake is not None else None
    client, cache = _live_client(args)
    grounder = None
    try:
        if args.ontology is not None:
            grounder = OntologyGrounder(args.ontology)
        with SqliteKernel(args.db) as kernel:
            swarm = ResearchSwarm(
                kernel,
                artifacts,
                extractor=client,
                falsifier=client,
                retriever=LakeRetriever(lake) if lake is not None else None,
                grounder=grounder,
                session_id=args.session,
                fulltext_root=args.fulltext_root,
            )
            result = asyncio.run(swarm.run(_query(args)))
    finally:
        if lake is not None:
            lake.close()
        if grounder is not None:
            grounder.close()
        if cache is not None:
            cache.close()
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
    run.add_argument("--ontology", type=Path, help="ontology.db for CURIE grounding")
    run.add_argument(
        "--fulltext-root",
        type=Path,
        dest="fulltext_root",
        help="directory of open bodies named by the lake oa_body_uri",
    )
    run.add_argument("--model", default="", help="model id; omit for an offline run")
    run.add_argument("--base-url", default=DEFAULT_BASE_URL, dest="base_url")
    run.add_argument("--api-key-env", default="LISE_LLM_API_KEY", dest="api_key_env")
    run.add_argument("--llm-cache", type=Path, dest="llm_cache")
    run.add_argument("--reasoning-effort", default="", dest="reasoning_effort")
    run.add_argument("--timeout", type=float, default=300.0)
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
