"""The production server: one command over a live corpus, lake and ontology.

`lise-web demo` serves the deterministic stand; `lise-web serve` answers the same
HTTP contract over the databases a researcher actually has. Nothing here
invents a fact: the swarm, the bio bus and the read models are the same objects
the demo uses, wired to real files.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from lise.artifacts import ArtifactStore, FileArtifactStore
from lise.kernel import LiseStore, SqliteKernel
from lise.llm import DEFAULT_BASE_URL, LlmCache, LlmConfig, OpenAiCompatibleClient
from lise.models import ValidationError
from lise_lake.retriever import LakeRetriever
from lise_lake.store import LakeStore
from lise_ontology.grounder import OntologyGrounder
from lise_swarm.engine import ResearchSwarm
from lise_web.bio import DynamicBioProvider
from lise_web.services import WebServices

__all__ = ["SERVE_HOST", "SERVE_PORT", "ServeApp", "build_parser", "build_services", "main"]

SERVE_HOST = "127.0.0.1"
SERVE_PORT = 8765


class ServeApp:
    """The assembled services plus the closers that release them."""

    def __init__(self, services: WebServices, closers: Sequence[Callable[[], Any]]) -> None:
        self.services = services
        self._closers = list(closers)

    def close(self) -> None:
        while self._closers:
            closer = self._closers.pop()
            with contextlib.suppress(Exception):  # a failed close must not stop the rest
                closer()


def build_services(args: argparse.Namespace) -> ServeApp:
    """Open the databases named on the command line and wire one app to them."""
    if args.db is None:
        raise ValidationError("serve needs --db")
    if args.artifacts is None:
        raise ValidationError("serve needs --artifacts")
    kernel = SqliteKernel(args.db)
    store: LiseStore = kernel
    closers: list[Callable[[], Any]] = [kernel.close]
    artifacts: ArtifactStore = FileArtifactStore(args.artifacts)
    lake: LakeStore | None = None
    retriever: LakeRetriever | None = None
    grounder: OntologyGrounder | None = None
    cache: LlmCache | None = None
    client: OpenAiCompatibleClient | None = None
    try:
        if args.ontology is not None:
            grounder = OntologyGrounder(args.ontology)
            closers.append(grounder.close)
        if args.lake is not None:
            lake = LakeStore(args.lake)
            closers.append(lake.close)
            retriever = LakeRetriever(lake, grounder=grounder)
        if args.model:
            key = os.environ.get(args.api_key_env, "")
            if not key:
                raise ValidationError(
                    f"serve with --model needs the API key in the {args.api_key_env} environment variable"
                )
            if args.llm_cache is not None:
                cache = LlmCache(args.llm_cache)
                closers.append(cache.close)
            client = OpenAiCompatibleClient(
                LlmConfig(
                    model=args.model,
                    base_url=args.base_url,
                    api_key=key,
                    timeout=args.timeout,
                ),
                cache=cache,
            )
    except BaseException:
        for closer in reversed(closers):
            with contextlib.suppress(Exception):
                closer()
        raise

    fulltext_root = args.fulltext_root

    def swarm_factory() -> ResearchSwarm:
        return ResearchSwarm(
            store,
            artifacts,
            extractor=client,
            falsifier=client,
            retriever=retriever,
            grounder=grounder,
            session_id="web",
            fulltext_root=fulltext_root,
        )

    transport: Any = None
    if args.bio_cache is not None:
        from lise_bio.live import CachedHttpBioTransport

        transport = CachedHttpBioTransport(args.bio_cache)
    bio = DynamicBioProvider(
        store=store,
        artifacts=artifacts,
        transport=transport,
        target_organism=args.target_organism,
    )
    services = WebServices(
        store=store,
        artifacts=artifacts,
        swarm_factory=swarm_factory,
        demo=False,
        target_organism=args.target_organism,
        frontend_dist=args.frontend_dist,
        bio=bio,
        grounder=grounder,
        model_name=args.model,
        model_configured=client is not None,
        lake_available=retriever is not None,
    )
    return ServeApp(services, closers)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lise-web serve", description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--lake", type=Path)
    parser.add_argument("--ontology", type=Path)
    parser.add_argument("--bio-cache", type=Path, dest="bio_cache")
    parser.add_argument("--model", default="")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, dest="base_url")
    parser.add_argument("--api-key-env", default="LISE_LLM_API_KEY", dest="api_key_env")
    parser.add_argument("--llm-cache", type=Path, dest="llm_cache")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--fulltext-root", type=Path, dest="fulltext_root")
    parser.add_argument("--frontend-dist", type=Path, dest="frontend_dist")
    parser.add_argument("--target-organism", default="NCBITaxon:9606", dest="target_organism")
    parser.add_argument("--host", default=SERVE_HOST)
    parser.add_argument("--port", type=int, default=SERVE_PORT)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Console entry point for serve: parse, open the databases, run uvicorn."""
    args = build_parser().parse_args(argv)
    try:
        app = build_services(args)
    except ValidationError as exc:
        print(f"lise-web serve: {exc}", file=sys.stderr)
        return 2
    try:
        import uvicorn

        from lise_web.app import create_app

        uvicorn.run(
            create_app(app.services),
            host=str(args.host),
            port=int(args.port),
            log_level="info",
        )
    finally:
        app.close()
    return 0
