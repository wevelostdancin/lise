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
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from lise.artifacts import ArtifactStore, FileArtifactStore
from lise.config import default_config_path, resolve_config
from lise.kernel import LiseStore, SqliteKernel
from lise.llm import LlmCache, LlmConfig, OpenAiCompatibleClient
from lise.models import ValidationError
from lise_lake.retriever import LakeRetriever
from lise_lake.store import LakeStore
from lise_ontology.grounder import OntologyGrounder
from lise_swarm.engine import ResearchSwarm
from lise_web.bio import DynamicBioProvider
from lise_web.services import WebServices
from lise_web.settings import SettingsStore

__all__ = [
    "SERVE_HOST",
    "SERVE_PORT",
    "ServeApp",
    "ServePaths",
    "build_parser",
    "build_services",
    "main",
]

SERVE_HOST = "127.0.0.1"
SERVE_PORT = 8765


@dataclass(frozen=True)
class ServePaths:
    """The resolved file paths printed by serve --data-dir."""

    db: Path
    artifacts: Path
    lake: Path | None = None
    ontology: Path | None = None
    llm_cache: Path | None = None

    def lines(self) -> list[str]:
        rows = [f"db={self.db}", f"artifacts={self.artifacts}"]
        for name, value in (
            ("lake", self.lake),
            ("ontology", self.ontology),
            ("llm-cache", self.llm_cache),
        ):
            if value is not None:
                rows.append(f"{name}={value}")
        return rows


def _resolve_paths(
    args: argparse.Namespace, data_dir: Path, *, derive_optional: bool
) -> ServePaths:
    """Explicit flags always win; derived extras exist only with --data-dir."""

    def optional(name: str, explicit: Path | None) -> Path | None:
        if explicit is not None:
            return explicit
        if not derive_optional:
            return None
        candidate = data_dir / name
        return candidate if candidate.exists() else None

    return ServePaths(
        db=args.db if args.db is not None else data_dir / "corpus.db",
        artifacts=args.artifacts if args.artifacts is not None else data_dir / "artifacts",
        lake=optional("lake.db", args.lake),
        ontology=optional("ontology.db", args.ontology),
        llm_cache=optional("llm-cache.db", args.llm_cache),
    )


class ServeApp:
    """The assembled services plus the closers that release them."""

    def __init__(
        self,
        services: WebServices,
        closers: Sequence[Callable[[], Any]],
        settings: SettingsStore,
        paths: ServePaths | None = None,
    ) -> None:
        self.services = services
        self._closers = list(closers)
        self.settings = settings
        self.paths = paths

    def close(self) -> None:
        while self._closers:
            closer = self._closers.pop()
            with contextlib.suppress(Exception):  # a failed close must not stop the rest
                closer()


def build_services(args: argparse.Namespace, settings: SettingsStore | None = None) -> ServeApp:
    """Open the databases named on the command line and wire one app to them."""
    cfg = resolve_config(
        {
            "data_dir": args.data_dir,
            "model": args.model,
            "base_url": args.base_url,
            "api_key_env": args.api_key_env,
        }
    )
    if (
        args.data_dir is None
        and args.db is None
        and args.artifacts is None
        and not default_config_path().is_file()
        and not os.environ.get("LISE_DATA_DIR")
    ):
        raise ValidationError("serve needs --data-dir, --db/--artifacts, or a configured data dir")
    paths = _resolve_paths(args, cfg.data_dir, derive_optional=args.data_dir is not None)
    paths.db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    paths.artifacts.mkdir(mode=0o700, parents=True, exist_ok=True)
    frontend_dist = args.frontend_dist
    if frontend_dist is None:
        env_dist = os.environ.get("LISE_FRONTEND_DIST")
        if env_dist:
            frontend_dist = Path(env_dist)

    kernel = SqliteKernel(paths.db)
    store: LiseStore = kernel
    closers: list[Callable[[], Any]] = [kernel.close]
    artifacts: ArtifactStore = FileArtifactStore(paths.artifacts)
    lake: LakeStore | None = None
    retriever: LakeRetriever | None = None
    grounder: OntologyGrounder | None = None
    cache: LlmCache | None = None
    client: OpenAiCompatibleClient | None = None
    try:
        if paths.ontology is not None:
            grounder = OntologyGrounder(paths.ontology)
            closers.append(grounder.close)
        if paths.lake is not None:
            lake = LakeStore(paths.lake)
            closers.append(lake.close)
            retriever = LakeRetriever(lake, grounder=grounder)
        if cfg.model:
            key = os.environ.get(cfg.api_key_env, "")
            if not key:
                raise ValidationError(
                    f"serve with a model needs the API key in the {cfg.api_key_env} "
                    "environment variable"
                )
            if paths.llm_cache is not None:
                cache = LlmCache(paths.llm_cache)
                closers.append(cache.close)
            client = OpenAiCompatibleClient(
                LlmConfig(
                    model=cfg.model,
                    base_url=cfg.base_url,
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
        frontend_dist=frontend_dist,
        bio=bio,
        grounder=grounder,
        model_name=cfg.model,
        model_configured=client is not None,
        lake_available=retriever is not None,
    )
    if settings is None:
        settings = SettingsStore(config=cfg, path=default_config_path())
    else:
        settings = replace(settings, config=cfg)
    return ServeApp(services, closers, settings=settings, paths=paths)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lise-web serve", description=__doc__)
    parser.add_argument("--data-dir", type=Path, dest="data_dir")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--lake", type=Path)
    parser.add_argument("--ontology", type=Path)
    parser.add_argument("--bio-cache", type=Path, dest="bio_cache")
    parser.add_argument("--model", default=None)
    parser.add_argument("--base-url", default=None, dest="base_url")
    parser.add_argument("--api-key-env", default=None, dest="api_key_env")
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
        settings = SettingsStore.from_disk()
        app = build_services(args, settings=settings)
    except (ValidationError, OSError) as exc:
        print(f"lise-web serve: {exc}", file=sys.stderr)
        return 2
    if app.paths is not None:
        for line in app.paths.lines():
            print(line)
    try:
        import uvicorn

        from lise_web.app import create_app

        uvicorn.run(
            create_app(app.services, settings=app.settings),
            host=str(args.host),
            port=int(args.port),
            log_level="info",
        )
    finally:
        app.close()
    return 0
