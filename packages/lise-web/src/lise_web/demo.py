"""Deterministic offline demo stand: one command, no model key, no network.

The stand seeds a small but provenance-complete corpus from `demo_data/`, runs
the real `ResearchSwarm` with in-process extractor and falsifier, and serves
the built frontend when it is present.
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import signal
import threading
import time
import webbrowser
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn

from lise.artifacts import ArtifactStore, FileArtifactStore
from lise.extractor import ExtractionPrompt, RawExtraction
from lise.kernel import LiseStore, SqliteKernel
from lise.models import Paper, ValidationError
from lise.service import attach_paper
from lise_swarm.engine import ResearchSwarm
from lise_swarm.zoom_in import ZOOM_PROMPT_VERSION
from lise_web.app import create_app
from lise_web.bio import RealBioProvider
from lise_web.services import WebServices

__all__ = [
    "DEMO_HOST",
    "DEMO_PORT",
    "DemoExtractor",
    "DemoFalsifier",
    "main",
    "seed_demo_data",
]

_LOG = logging.getLogger("lise_web.demo")
DEMO_HOST = "127.0.0.1"
DEMO_PORT = 8765
_DEMO_NAME = ".lise-web-demo"
_FILLER_CLAIM: dict[str, Any] = {"claims": [], "contexts": []}

#: Blocks the stand indexes so the follow-up zoom has a real table fact to find.
#: The sentence must exist in the article text; a span that does not is a bug in
#: the demo data, not a block to guess at.
_DEMO_ZOOM_BLOCKS: dict[str, tuple[str, str]] = {
    "demo-mdm2-human-b": (
        "Table 2",
        "Nutlin-3a increased cell viability in human MDM2 wild-type cells.",
    ),
}


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _load_corpus() -> dict[str, Any]:
    payload = (Path(__file__).parent / "demo_data" / "corpus.json").read_text(encoding="utf-8")
    corpus: dict[str, Any] = json.loads(payload)
    return corpus


class DemoExtractor:
    """Prepared answers keyed by corpus entity id; quotes must match the prompt."""

    def __init__(self, answers: dict[str, dict[str, Any]], *, pace_seconds: float = 0.0) -> None:
        self._answers = answers
        self._pace_seconds = max(0.0, pace_seconds)

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction:
        # A demo-only pace makes wave transitions observable in a browser and in
        # a Playwright run; a real extractor has its own provider latency.
        if self._pace_seconds:
            time.sleep(self._pace_seconds)
        if prompt.prompt_version == ZOOM_PROMPT_VERSION:
            return self._zoom_answer(prompt)
        answer = self._answers.get(prompt.paper_id) or _FILLER_CLAIM
        claims: list[dict[str, Any]] = []
        for item in answer.get("claims") or ():
            quote = str(item.get("quote") or "")
            if quote not in prompt.text:
                raise ValidationError(
                    f"demo answer for {prompt.paper_id} quotes text the prompt did not see"
                )
            claims.append(
                {
                    "text": str(item.get("text") or ""),
                    "quote": quote,
                    "locator": str(item.get("locator") or "Results"),
                    "facets": dict(item.get("facets") or {}),
                }
            )
        body: dict[str, Any] = {"claims": claims}
        contexts = answer.get("contexts") or ()
        if contexts:
            for item in contexts:
                if str(item.get("quote") or "") not in prompt.text:
                    raise ValidationError(
                        f"demo context for {prompt.paper_id} quotes text the prompt did not see"
                    )
            body["contexts"] = list(contexts)
        prompt_tokens = max(1, len(prompt.text) // 4)
        completion_tokens = max(1, len(json.dumps(body)) // 4)
        return RawExtraction(
            raw_json=json.dumps(body, ensure_ascii=False),
            model="demo",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

    def _zoom_answer(self, prompt: ExtractionPrompt) -> RawExtraction:
        """One fact read from the block the zoom sent, not from the paper."""
        line = next((part.strip() for part in prompt.text.splitlines() if part.strip()), "")
        body = {
            "claims": [
                {
                    "text": "Nutlin-3a raised viability in the human arm at 10 µM",
                    "quote": line,
                    "locator": "Table 2",
                    "facets": {
                        "system": "human MDM2 wild-type cells",
                        "intervention": "Nutlin-3a",
                        "outcome": "cell viability",
                        "outcome_class": "cell_growth",
                        "direction": "increase",
                        "study_type": "in_vitro",
                        "dosage": "10 micromolar",
                    },
                }
            ]
        }
        return RawExtraction(
            raw_json=json.dumps(body, ensure_ascii=False),
            model="demo",
            prompt_tokens=max(1, len(prompt.text) // 4),
            completion_tokens=max(1, len(line) // 4),
        )


class DemoFalsifier:
    """One deterministic counterexample, limitation and decisive test."""

    def __init__(self, *, pace_seconds: float = 0.0) -> None:
        self._pace_seconds = max(0.0, pace_seconds)

    def complete(self, _prompt: ExtractionPrompt) -> RawExtraction:
        if self._pace_seconds:
            time.sleep(self._pace_seconds)
        body = {
            "counterexamples": [
                {
                    "index": 0,
                    "justification": (
                        "The mouse dose is a mass-per-kg regime, not the human in-vitro "
                        "concentration, so the two arms are not dose-matched."
                    ),
                }
            ],
            "limitation": None,
            "test": (
                "Repeat the human-cell viability assay across a matched free-drug "
                "concentration series and pre-register the equivalence margin."
            ),
        }
        raw = json.dumps(body, ensure_ascii=False)
        return RawExtraction(
            raw_json=raw,
            model="demo",
            prompt_tokens=max(1, len(raw) // 4),
            completion_tokens=max(1, len(raw) // 4),
        )


def _frontend_dist() -> Path | None:
    candidate = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    return candidate if (candidate / "index.html").is_file() else None


def seed_demo_data(
    workdir: Path, *, store: LiseStore | None = None, pace_seconds: float = 0.0
) -> WebServices:
    """Seed the corpus and build services; the returned store owns the session."""
    data = _load_corpus()
    workdir.mkdir(parents=True, exist_ok=True)
    kernel = store or SqliteKernel(workdir / "corpus.db")
    artifacts: ArtifactStore = FileArtifactStore(workdir / "artifacts")
    topic = data["topic"]
    topic_id = str(topic["id"])
    kernel.corpus().add_topic(
        topic_id,
        title=str(topic["title"]),
        question=str(data["question"]),
        created_at=_now(),
    )

    answers: dict[str, dict[str, Any]] = {}
    paper_ids: list[str] = []
    for paper in data["papers"]:
        paper_id = attach_paper(
            kernel,
            Paper(
                title=str(paper["title"]),
                authors=tuple(str(item) for item in paper.get("authors") or ()),
                year=int(paper["year"]),
                local_id=str(paper["local_id"]),
                source="manual",
                license=str(paper.get("license") or ""),
                allowed_use=str(paper.get("allowed_use") or "unknown"),
                is_retracted=bool(paper.get("is_retracted")),
                retraction_checked_at=paper.get("retraction_checked_at"),
            ),
            session_id="demo",
            topic_id=topic_id,
            artifact_store=artifacts,
            artifact_text=str(paper["artifact"]),
        )
        paper_ids.append(paper_id)
        block = _DEMO_ZOOM_BLOCKS.get(str(paper["local_id"]))
        if block is not None:
            locator, sentence = block
            text = str(paper["artifact"])
            if sentence not in text:
                raise ValidationError(
                    f"demo block {locator} quotes a sentence the artifact does not contain"
                )
            start = text.index(sentence)
            kernel.corpus().index_paper_blocks(
                paper_id, [(locator, "table-row", start, start + len(sentence), sentence)]
            )
        answers[paper_id] = {
            "claims": list(paper.get("claims") or ()),
            "contexts": list(paper.get("contexts") or ()),
        }

    def swarm_factory() -> ResearchSwarm:
        return ResearchSwarm(
            kernel,
            artifacts,
            extractor=DemoExtractor(answers, pace_seconds=pace_seconds),
            falsifier=DemoFalsifier(pace_seconds=pace_seconds),
            session_id="demo",
            topic_id=topic_id,
        )

    target_organism = str(data["target_organism"])
    return WebServices(
        store=kernel,
        artifacts=artifacts,
        swarm_factory=swarm_factory,
        demo=True,
        demo_question=str(data["question"]),
        demo_topic_id=topic_id,
        demo_paper_ids=tuple(paper_ids),
        demo_bio_curies=tuple(str(item) for item in data["bio_curies"]),
        target_organism=target_organism,
        frontend_dist=_frontend_dist(),
        bio=RealBioProvider(
            kernel,
            artifacts,
            tuple(str(item) for item in data["bio_curies"]),
            target_organism=target_organism,
            topic_id=topic_id,
        ),
        model_name="demo",
    )


def _reset_workdir(workdir: Path) -> Path:
    """Delete only a demo directory resolved under the current working directory."""
    resolved = workdir.resolve()
    cwd = Path.cwd().resolve()
    if (
        resolved == cwd
        or cwd not in resolved.parents
        or resolved == Path.home().resolve()
        or not resolved.name.startswith(".")
        or resolved.parent != cwd
    ):
        raise ValueError(f"refusing to reset a workdir outside the demo scope: {resolved}")
    if resolved.exists():
        _LOG.info("resetting demo workdir %s", resolved)
        shutil.rmtree(resolved)
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def _run_demo(
    *,
    host: str,
    port: int,
    workdir: str,
    no_browser: bool,
    reset: bool,
    pace_ms: int = 0,
) -> int:
    del reset  # A demo launch always starts clean; the flag is explicit only.
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("the demo stand binds loopback only")
    if "demo" not in Path(workdir).name.casefold():
        raise ValueError("the demo workdir name must contain 'demo' (refuses .git/.venv)")
    resolved = _reset_workdir(Path(workdir))
    services = seed_demo_data(resolved, pace_seconds=max(0, pace_ms) / 1000.0)
    app = create_app(services)

    config = uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="lise-web-demo", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20.0
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    if not server.started:
        raise RuntimeError("the demo server did not become ready")
    print(f"LISE_WEB_READY http://{host}:{port}", flush=True)
    if not no_browser:
        try:
            webbrowser.open(f"http://{host}:{port}/")
        except Exception:  # pragma: no cover - headless environments
            _LOG.info("no browser available; the stand is still serving")

    def stop(_signum: int, _frame: object) -> None:
        server.should_exit = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    while thread.is_alive():
        thread.join(timeout=0.5)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Console entry point: `lise-web demo --host ... --port ...`."""
    parser = argparse.ArgumentParser(prog="lise-web")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="serve the offline demo stand")
    demo.add_argument("--host", default=DEMO_HOST)
    demo.add_argument("--port", type=int, default=DEMO_PORT)
    demo.add_argument("--workdir", default=_DEMO_NAME)
    demo.add_argument("--no-browser", action="store_true")
    demo.add_argument("--reset", action="store_true")
    demo.add_argument("--pace-ms", type=int, default=0, help="demo-only delay per model call")
    args = parser.parse_args(argv)
    if args.command != "demo":
        parser.error("only the demo command is available")
    return _run_demo(
        host=str(args.host),
        port=int(args.port),
        workdir=str(args.workdir),
        no_browser=bool(args.no_browser),
        reset=bool(args.reset),
        pace_ms=int(args.pace_ms),
    )


if __name__ == "__main__":  # pragma: no cover - console script path
    raise SystemExit(main())
