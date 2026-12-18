"""Command-line interface for lise (entry point lise.cli:main)."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from lise import __version__
from lise.artifacts import FileArtifactStore
from lise.bibtex import export_bibtex
from lise.claimcheck import check_paper, check_paper_batch
from lise.config import default_config_path, resolve_config, save_config
from lise.decisions import decision_trace, list_decisions
from lise.eval import (
    arena,
    citation_fidelity,
    retraction_free_rate,
    temporal_holdout,
    token_usage,
)
from lise.extract import (
    MentionScope,
    apply_extract_batch,
    extract_mentions,
    load_extract_batch,
)
from lise.extractor import ExtractorClient, build_extraction_prompt, compile_extract_batch
from lise.falsify import attempts, falsify, record_falsification
from lise.ingest.cache import HttpCache
from lise.ingest.errors import IngestError, TransportError
from lise.ingest.fulltext import PmcFullTextResolver
from lise.ingest.http import DEFAULT_POLICIES, HttpClient, default_policies
from lise.ingest.pipeline import Ingestor, IngestReport
from lise.ingest.retraction import RetractionWatcher
from lise.ingest.sources.base import SourceAdapter
from lise.kernel import SqliteKernel
from lise.llm import (
    DEFAULT_BASE_URL,
    LlmCache,
    LlmConfig,
    OpenAiCompatibleClient,
    cheap_model_check,
)
from lise.models import Lineage, ValidationError
from lise.novelty import judge_novelty
from lise.packbuild import DEFAULT_BASE_URL as PACK_BASE_URL
from lise.packbuild import build_pack, fetch_pack
from lise.packs import export_pack, import_pack, verify_pack
from lise.profiles import PROFILE_NAMES, resolve_profile
from lise.questions import (
    append_answer,
    create_question,
    get_question,
    list_questions,
    list_versions,
    question_diff,
)
from lise.report import evidence_status, investigate, render_markdown
from lise.resolve import contradiction_matrix, corpus_conflicts
from lise.score import QUOTE_MATCH_MODES, load_golden, score_case
from lise.select import apply_selection, build_selection_prompt, parse_selection
from lise.service import citecheck, list_entities
from lise.store import SqliteCorpusStore
from lise.topics import list_topics

__all__ = ["build_parser", "main"]

_COUNT_FIELDS = {
    "paper": "papers",
    "claim": "claims",
    "method": "methods",
    "hypothesis": "hypotheses",
    "entity": "entities",
}


def _cmd_init(args: argparse.Namespace) -> int:
    """Create or migrate the schema and report the version."""
    with SqliteKernel(args.db) as kernel:
        print(f"lise {__version__}: {args.db} (schema v{kernel.schema_version})")
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    """Create a local data directory, write config and report the next step.

    Non-interactive and idempotent. A model check is opt-in; it uses one cheap
    call and only ever reports the provider's name, never the key or its value.
    """
    key = ""
    try:
        cfg = resolve_config(
            {
                "data_dir": args.data_dir,
                "model": args.model,
                "base_url": args.base_url,
                "api_key_env": args.api_key_env,
                "lang": args.lang,
            }
        )
        data_dir = cfg.data_dir
        data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        data_dir.chmod(0o700)
        artifacts = data_dir / "artifacts"
        artifacts.mkdir(mode=0o700, exist_ok=True)
        artifacts.chmod(0o700)
        db = data_dir / "corpus.db"
        with SqliteKernel(db):
            pass
        config_path = default_config_path()
        save_config(cfg, config_path)
        key = os.environ.get(cfg.api_key_env, "")
        model_check = "skipped"
        if args.check_model:
            if not cfg.model.strip():
                raise ValidationError("model not configured")
            if not key:
                raise ValidationError(f"API key is not set in {cfg.api_key_env}")
            ok, error = cheap_model_check(cfg.model, cfg.base_url, key)
            if not ok:
                raise RuntimeError(error or "model check failed")
            model_check = "ok"
        imported: dict[str, int] = {}
        if args.pack is not None:
            with SqliteKernel(db) as kernel:
                report = import_pack(kernel, args.pack, artifact_store=FileArtifactStore(artifacts))
            imported = dict(report.imported)
    except (ValidationError, OSError, RuntimeError) as exc:
        message = str(exc)
        print(f"setup: {message.replace(key, '[redacted]') if key else message}", file=sys.stderr)
        return 2

    url = "http://127.0.0.1:8765"
    next_step = f"lise-web serve --data-dir {data_dir}"
    result: dict[str, Any] = {
        "config": str(config_path),
        "data_dir": str(data_dir),
        "db": str(db),
        "artifacts": str(artifacts),
        "model": cfg.model,
        "base_url": cfg.base_url,
        "api_key_env": cfg.api_key_env,
        "lang": cfg.lang,
        "model_check": model_check,
        "pack": str(args.pack) if args.pack is not None else None,
        "imported": imported,
        "url": url,
        "next_step": next_step,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"lise setup: {data_dir}")
        print(f"  db: {db}")
        print(f"  artifacts: {artifacts}")
        print(f"  config: {config_path} (0600)")
        print(f"  model: {cfg.model or '(not configured)'}")
        print(f"  model check: {model_check}")
        print(f"open {url}")
        print(f"next: {next_step}")
    return 0


def _cmd_topics(args: argparse.Namespace) -> int:
    """Print every topic with its entity counts."""
    with SqliteKernel(args.db) as kernel:
        topics = list_topics(kernel)
        if not topics:
            print("no topics yet")
            return 0
        for topic in topics:
            parts = [
                f"{plural}={topic[plural]}" for plural in _COUNT_FIELDS.values() if topic[plural]
            ]
            print(f"{topic['id'][:12]}  {topic['title']}  ({' '.join(parts)})")
    return 0


def _cmd_decisions(args: argparse.Namespace) -> int:
    """Print one run's decision journal, or every decision about one citation."""
    with SqliteKernel(args.db) as kernel:
        if args.citation:
            rows = decision_trace(kernel, args.citation)
        else:
            if kernel.get_run(args.run) is None:
                print(f"unknown run {args.run!r}", file=sys.stderr)
                return 1
            rows = list_decisions(kernel, args.run, stage=args.stage)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("no decisions")
        return 0
    for row in rows:
        token = f" [{row['citation_token']}]" if row["citation_token"] else ""
        print(
            f"{row['seq']:>3} {row['stage']:<9} {row['action']:<9} "
            f"{row['reason_code']:<14} {row['subject_id'][:12]:<12} {row['reason']}{token}"
        )
    return 0


def _cmd_question(args: argparse.Namespace) -> int:
    """Create, inspect and diff research questions and their answer versions."""
    action = args.question_action
    try:
        with SqliteKernel(args.db) as kernel:
            if action == "create":
                question_id = create_question(
                    kernel,
                    args.text,
                    domain=args.domain,
                    topic_id=args.topic_id,
                    created_by=args.created_by,
                )
                body: Any = get_question(kernel, question_id)
            elif action == "list":
                body = list_questions(kernel, limit=args.limit)
            elif action == "show":
                body = get_question(kernel, args.id)
                if args.versions:
                    body = list_versions(kernel, args.id)
            elif action == "answer":
                config = json.loads(args.config_state) if args.config_state else None
                if args.from_run:
                    run = kernel.get_run(args.from_run)
                    if run is None:
                        print(f"unknown run {args.from_run!r}", file=sys.stderr)
                        return 1
                    config = config or {
                        "model": run["model"],
                        "prompt_version": run["prompt_version"],
                        "seed": run["seed"],
                        "temperature": run["payload"].get("temperature", 0.0),
                    }
                body = append_answer(
                    kernel,
                    args.id,
                    answer=json.loads(args.answer),
                    run_id=args.from_run,
                    cited_tokens=args.cited_token or (),
                    corpus_state=json.loads(args.corpus_state),
                    config_state=config or {},
                    note=args.note,
                )
            else:
                body = question_diff(kernel, args.id, args.from_version, args.to_version)
    except (ValidationError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        print(json.dumps(body, ensure_ascii=False, indent=2, sort_keys=True))
    elif action == "answer":
        print(f"version {body}")
    elif action == "diff":
        for key, value in body.items():
            print(f"{key}: {json.dumps(value, ensure_ascii=False, sort_keys=True)}")
    elif isinstance(body, list):
        for row in body:
            print(f"{row['id']}  {row['question_key']}  {row['text']}")
    else:
        print(f"{body['id']}  {body['question_key']}  {body['text']}")
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    """Print a short line per corpus entity."""
    with SqliteKernel(args.db) as kernel:
        rows = list_entities(
            kernel,
            session_id=args.session,
            topic_id=args.topic,
            kind=args.kind,
            limit=args.limit,
            offset=args.offset,
            before_id=args.before_id,
            published_before=args.published_before,
        )
    if not rows:
        print("no entities")
        return 0
    for row in rows:
        kind = str(row.get("kind") or "")
        entity_id = str(row.get("id") or "")
        scope = str(row.get("topic_id") or row.get("session_id") or "-")
        payload = row.get("payload")
        body = ""
        if isinstance(payload, Mapping):
            for key in ("title", "text", "description", "label"):
                if payload.get(key):
                    body = str(payload[key])
                    break
        print(f"{kind[:16]:<16} {entity_id[:12]}  {scope[:12]:<12}  {body}")
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    """Print one entity and its outgoing links as JSON."""
    artifacts = FileArtifactStore(args.artifacts) if args.artifacts is not None else None
    with SqliteKernel(args.db) as kernel:
        corpus = SqliteCorpusStore(kernel)
        entity = corpus.get(args.entity_id)
        if entity is None:
            print(f"unknown entity: {args.entity_id}", file=sys.stderr)
            return 1
        report: dict[str, Any] = {
            "id": entity.id,
            "kind": entity.kind,
            "topic_id": entity.topic_id,
            "session_id": entity.session_id,
            "created_at": entity.created_at,
            "payload": entity.payload,
            "links": [asdict(link) for link in corpus.links_of(entity.id)],
        }
        if entity.kind == "hypothesis":
            report["evidence_status"] = evidence_status(
                kernel,
                entity.id,
                artifact_store=artifacts,
                require_artifact=artifacts is not None,
            )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_bibtex(args: argparse.Namespace) -> int:
    """Write the scope's papers as BibTeX to stdout or to a file."""
    with SqliteKernel(args.db) as kernel:
        corpus = SqliteCorpusStore(kernel)
        try:
            text = export_bibtex(
                corpus,
                topic_id=args.topic,
                session_id=args.session,
                limit=args.limit,
            )
        except ValueError as exc:
            message = str(exc)
            if message.startswith("no papers in"):
                print("no papers in scope", file=sys.stderr)
            else:
                print(message, file=sys.stderr)
            return 1
        if args.topic is not None:
            papers = corpus.by_topic(args.topic, kind="paper")
        elif args.session is not None:
            papers = [
                entity for entity in corpus.by_session(args.session) if entity.kind == "paper"
            ]
        else:
            papers = []
        papers = papers[: args.limit]
    if args.out is not None:
        args.out.write_text(text, encoding="utf-8")
        print(f"wrote {len(papers)} entries to {args.out}")
    else:
        sys.stdout.write(text)
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    """Print the latest audit rows, newest first."""
    with SqliteKernel(args.db) as kernel:
        rows = kernel.audit_page(args.limit)
    if not rows:
        print("no audit rows")
        return 0
    for row in rows:
        actor = str(row["actor"])[:10]
        action = str(row["action"])[:20]
        detail = str(row["detail"])[:80]
        print(f"{row['created_at']}  {actor:<10} {action:<20} {detail}")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    """Print a citation report; exit 1 for an unknown or failing hypothesis."""
    with SqliteKernel(args.db) as kernel:
        corpus = SqliteCorpusStore(kernel)
        entity = corpus.get(args.hypothesis_id)
        if entity is None or entity.kind != "hypothesis":
            print(f"unknown hypothesis: {args.hypothesis_id}", file=sys.stderr)
            return 1
        artifacts = FileArtifactStore(args.artifacts) if args.artifacts is not None else None
        report = citecheck(
            kernel,
            args.hypothesis_id,
            artifact_store=artifacts,
            require_artifact=args.require_artifacts,
            require_edge_provenance=args.require_edge_provenance,
        )
    print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report.ok else 1


def _cmd_novelty(args: argparse.Namespace) -> int:
    """Ask whether one claim is new against its earlier condition cluster."""
    cache_path = args.cache if args.cache is not None else Path(f"{args.db}.llm-cache.db")
    try:
        config = _llm_config(args)
        with SqliteKernel(args.db) as kernel:
            cache = LlmCache(cache_path)
            try:
                client = _build_llm_client(args, cache)
                report = judge_novelty(
                    kernel,
                    args.claim,
                    client,
                    as_of=args.as_of,
                    limit=args.limit,
                    variants=args.variants,
                )
            finally:
                cache.close()
    except (TransportError, ValueError, OSError) as exc:
        print(f"novelty: {exc}", file=sys.stderr)
        return 1
    result = dict(report)
    result["model"] = config.model
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_investigate(args: argparse.Namespace) -> int:
    """Print the report of one hypothesis as Markdown or JSON; exit 1 on a failed citecheck."""
    payload: object | None = None
    if args.falsification is not None:
        try:
            payload = json.loads(args.falsification.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"investigate: {exc}", file=sys.stderr)
            return 1
    artifacts = FileArtifactStore(args.artifacts) if args.artifacts is not None else None
    with SqliteKernel(args.db) as kernel:
        try:
            report = investigate(
                kernel,
                args.hypothesis,
                falsification=payload,
                artifact_store=artifacts,
                require_artifact=args.require_artifacts,
            )
        except ValidationError as exc:
            print(f"investigate: {exc}", file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        text = render_markdown(report)
        if args.out is not None:
            args.out.write_text(text, encoding="utf-8")
        print(text, end="")
    return 0 if report["citations"]["ok"] else 1


def _cmd_contradictions(args: argparse.Namespace) -> int:
    """Print the contradiction matrix of one hypothesis as JSON."""
    with SqliteKernel(args.db) as kernel:
        try:
            matrix = contradiction_matrix(kernel, args.hypothesis_id)
        except ValidationError as exc:
            print(f"contradictions: {exc}", file=sys.stderr)
            return 1
    print(json.dumps(matrix, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_deltas(args: argparse.Namespace) -> int:
    """Scan the whole corpus for cross-paper disagreements and print them."""
    with SqliteKernel(args.db) as kernel:
        report = corpus_conflicts(kernel, topic_id=args.topic, limit=args.limit)
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    summary = report["summary"]
    print(
        f"claims={report['claims']} skipped={report['skipped']} groups={report['groups']}"
        f" contradictions={summary['contradiction']}"
        f" divergences={summary['conditional_divergence']}"
    )
    for pair in report["pairs"]:
        axes = ", ".join(pair["axes"]) or "-"
        print(
            f"{pair['verdict']:<22} {pair['a'][:8]} vs {pair['b'][:8]}"
            f"  axes={axes}  {pair['reason']}"
        )
    return 0


def _cmd_score_facets(args: argparse.Namespace) -> int:
    """Score one golden case against a produced batch and print its JSON report."""
    try:
        cases = load_golden(args.golden)
        case = next((item for item in cases if item.name == args.case), None)
        if case is None:
            print(f"score-facets: unknown case: {args.case}", file=sys.stderr)
            return 1
        batch = load_extract_batch(args.batch)
        report = score_case(
            case,
            batch.claims,
            include_unmatched=args.coverage,
            include_extra=args.include_extra,
            match_quotes=args.match_quotes,
        )
    except ValidationError as exc:
        print(f"score-facets: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_eval_corpus(args: argparse.Namespace) -> int:
    """Print the citation, retraction and optional temporal reports of a scope."""
    artifacts = FileArtifactStore(args.artifacts) if args.artifacts is not None else None
    try:
        with SqliteKernel(args.db) as kernel:
            corpus = SqliteCorpusStore(kernel)
            if args.session is not None:
                entities = corpus.by_session(args.session)
                scope = {"session": args.session}
            else:
                entities = corpus.by_topic(args.topic)
                scope = {"topic": args.topic}
            claims = [entity for entity in entities if entity.kind == "claim"]
            hypotheses = [entity for entity in entities if entity.kind == "hypothesis"]
            fidelity = citation_fidelity(kernel, claims, artifact_store=artifacts)
            retraction = retraction_free_rate(kernel, hypotheses)
            temporal = temporal_holdout(kernel, claims, cutoff=args.cutoff) if args.cutoff else None
    except ValidationError as exc:
        print(f"eval: {exc}", file=sys.stderr)
        return 1
    report = {
        "mode": "corpus",
        "scope": scope,
        "fidelity": fidelity,
        "retraction": retraction,
        "temporal": temporal,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_eval_tokens(args: argparse.Namespace) -> int:
    """Print the token usage of the named runs; price is not computed."""
    try:
        with SqliteKernel(args.db) as kernel:
            report = token_usage(kernel, args.run_id)
    except (ValueError, OSError) as exc:
        print(f"eval: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_eval_arena(args: argparse.Namespace) -> int:
    """Compare the extract batches in two directories on a golden set."""
    try:
        cases = load_golden(args.golden)
        runs: dict[str, dict[str, Any]] = {}
        meta: dict[str, dict[str, Any]] = {}
        for name, directory in (("a", args.a), ("b", args.b)):
            if directory is None:
                continue
            produced: dict[str, Any] = {}
            run_meta: dict[str, Any] = {}
            for path in sorted(directory.glob("*.json")):
                batch = load_extract_batch(path)
                produced[path.stem] = batch.claims
                if not run_meta:
                    run_meta = {
                        "run_id": batch.run_id or "",
                        "lineage": asdict(batch.lineage) if batch.lineage is not None else {},
                    }
            runs[name] = produced
            meta[name] = run_meta
        report = arena(
            cases,
            runs,
            meta=meta,
            include_extra=args.include_extra,
            match_quotes=args.match_quotes,
        )
    except ValidationError as exc:
        print(f"eval: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    """Apply one extractor batch and print its JSON report."""
    try:
        batch = load_extract_batch(args.input)
    except ValidationError as exc:
        print(f"extract: {exc}", file=sys.stderr)
        return 1
    artifacts = FileArtifactStore(args.artifacts) if args.artifacts is not None else None
    with SqliteKernel(args.db) as kernel:
        try:
            report = apply_extract_batch(kernel, batch, artifact_store=artifacts)
        except ValidationError as exc:
            print(f"extract: {exc}", file=sys.stderr)
            return 1
    print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_extract_claims(args: argparse.Namespace) -> int:
    """Call a model, register its manifest, then apply the validated batch."""
    # Same default as ingest: a paper's text lives beside the database unless
    # the caller points somewhere else.
    artifacts = FileArtifactStore(_artifacts_path(args))
    cache_path = args.cache if args.cache is not None else Path(f"{args.db}.llm-cache.db")
    try:
        config = _llm_config(args)
        with SqliteKernel(args.db) as kernel:
            prompt = build_extraction_prompt(kernel, args.paper, artifact_store=artifacts)
            run_id = args.run_id or "run-" + uuid4().hex[:12]
            cache = LlmCache(cache_path)
            try:
                client = _build_llm_client(args, cache)
                raw = client.complete(prompt)
            finally:
                cache.close()
            model = raw.model or config.model
            batch = compile_extract_batch(
                prompt,
                raw,
                session_id=args.session,
                topic_id=args.topic,
                run_id=run_id,
                lineage=Lineage(model=model, prompt_version=prompt.prompt_version, run_id=run_id),
                salvage=args.salvage,
            )
            kernel.add_run(
                run_id,
                model=raw.model or config.model,
                prompt_version=prompt.prompt_version,
                seed=str(config.seed or ""),
                payload={
                    "paper_id": prompt.paper_id,
                    "prompt_tokens": raw.prompt_tokens,
                    "completion_tokens": raw.completion_tokens,
                    "cached": raw.cached,
                    "response_sha256": raw.response_sha256,
                },
            )
            if args.out is not None:
                args.out.write_text(
                    json.dumps(batch.as_dict(), ensure_ascii=False, indent=2, sort_keys=True),
                    encoding="utf-8",
                )
            report = apply_extract_batch(kernel, batch, artifact_store=artifacts)
    except (TransportError, ValueError, OSError) as exc:
        # ValidationError and a bad LlmConfig are both ValueErrors.
        print(f"extract-claims: {exc}", file=sys.stderr)
        return 1
    model = raw.model or config.model
    result = {
        "run_id": run_id,
        "paper_id": prompt.paper_id,
        "model": model,
        "prompt_version": prompt.prompt_version,
        "prompt_tokens": raw.prompt_tokens,
        "completion_tokens": raw.completion_tokens,
        "cached": raw.cached,
        "claims": list(report.claims),
        "mentions_written": report.mentions_written,
        "mentions_existing": report.mentions_existing,
        "rejected": [{"index": item.index, "reason": item.reason} for item in batch.rejected],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_falsify(args: argparse.Namespace) -> int:
    """Ask the model to falsify one hypothesis; print the report, record on request."""
    cache_path = args.cache if args.cache is not None else Path(f"{args.db}.llm-cache.db")
    try:
        config = _llm_config(args)
        with SqliteKernel(args.db) as kernel:
            cache = LlmCache(cache_path)
            try:
                client = _build_llm_client(args, cache)
                report = falsify(kernel, args.hypothesis, client, candidates=args.limit)
                result = dict(report)
                result["model"] = report["model"] or config.model
                if args.record:
                    result["record"] = record_falsification(
                        kernel,
                        FileArtifactStore(_artifacts_path(args)),
                        result,
                        run_id=args.run_id,
                    )
            finally:
                cache.close()
    except (TransportError, ValueError, OSError) as exc:
        print(f"falsify: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_attempts(args: argparse.Namespace) -> int:
    """List the recorded falsifications of one hypothesis."""
    artifacts = FileArtifactStore(args.artifacts) if args.artifacts is not None else None
    try:
        with SqliteKernel(args.db) as kernel:
            result = attempts(kernel, args.hypothesis, artifacts=artifacts, limit=args.limit)
    except (ValueError, OSError) as exc:
        print(f"attempts: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_verify_claims(args: argparse.Namespace) -> int:
    """Ask a second model whether the paper's claims follow from their quotes."""
    cache_path = args.cache if args.cache is not None else Path(f"{args.db}.llm-cache.db")
    try:
        config = _llm_config(args)
        with SqliteKernel(args.db) as kernel:
            cache = LlmCache(cache_path)
            try:
                client = _build_llm_client(args, cache)
                if args.batch:
                    report = check_paper_batch(kernel, args.paper, client, limit=args.limit)
                else:
                    report = check_paper(kernel, args.paper, client, limit=args.limit)
            finally:
                cache.close()
    except (TransportError, ValueError, OSError) as exc:
        print(f"verify-claims: {exc}", file=sys.stderr)
        return 1
    result = dict(report)
    if args.batch:
        result["mode"] = "batch"
    result["model"] = config.model
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_select_evidence(args: argparse.Namespace) -> int:
    """Ask the model which claims of one paper answer a hypothesis, and link them."""
    cache_path = args.cache if args.cache is not None else Path(f"{args.db}.llm-cache.db")
    try:
        config = _llm_config(args)
        with SqliteKernel(args.db) as kernel:
            corpus = kernel.corpus()
            hypothesis = corpus.get(args.hypothesis)
            if hypothesis is None or hypothesis.kind != "hypothesis":
                raise ValidationError(f"unknown hypothesis {args.hypothesis!r}")
            question = args.question or str(hypothesis.payload.get("text") or "")
            claims = [
                {
                    "id": entity.id,
                    "text": entity.payload.get("text", ""),
                    "quote": entity.payload.get("quote", ""),
                    "facets": entity.payload.get("facets") or {},
                }
                for entity in corpus.claims_of(args.paper)
            ]
            if not claims:
                raise ValidationError(f"paper {args.paper!r} has no extracted claims")
            run_id = args.run_id or "select-" + uuid4().hex[:12]
            cache = LlmCache(cache_path)
            try:
                client = _build_llm_client(args, cache)
                prompt = build_selection_prompt(args.paper, question, claims)
                raw = client.complete(prompt)
            finally:
                cache.close()
            selected = parse_selection(raw.raw_json, claims)
            written = apply_selection(
                kernel, args.hypothesis, selected, session_id=args.session, run_id=run_id
            )
            kernel.add_run(
                run_id,
                model=raw.model or config.model,
                prompt_version=prompt.prompt_version,
                seed=str(config.seed or ""),
                payload={
                    "kind": "selection",
                    "paper_id": args.paper,
                    "hypothesis_id": args.hypothesis,
                    "prompt_tokens": raw.prompt_tokens,
                    "completion_tokens": raw.completion_tokens,
                    "cached": raw.cached,
                    "response_sha256": raw.response_sha256,
                },
            )
    except (TransportError, ValueError, OSError) as exc:
        print(f"select-evidence: {exc}", file=sys.stderr)
        return 1
    result = {
        "run_id": run_id,
        "hypothesis_id": args.hypothesis,
        "paper_id": args.paper,
        "question": question,
        "model": raw.model or config.model,
        "prompt_version": prompt.prompt_version,
        "prompt_tokens": raw.prompt_tokens,
        "completion_tokens": raw.completion_tokens,
        "cached": raw.cached,
        "claims_shown": len(claims),
        "selected": [selection.claim_id for selection in selected],
        "relations": {selection.claim_id: selection.relation for selection in selected},
        "linked": written,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_find(args: argparse.Namespace) -> int:
    """Rank claims or papers for a query with the lexical index; no model, no network."""
    if args.kind == "paper" and args.paper is not None:
        print("find: --paper applies to claims, not to papers", file=sys.stderr)
        return 2
    with SqliteKernel(args.db) as kernel:
        corpus = kernel.corpus()
        if args.kind == "paper":
            found = corpus.find_papers(args.query, limit=args.limit)
        else:
            found = corpus.find_claims(args.query, paper_id=args.paper, limit=args.limit)
    rows = [
        {
            "id": entity.id,
            "kind": entity.kind,
            "paper_id": str(entity.payload.get("paper_id") or ""),
            "title": str(entity.payload.get("title") or ""),
            "text": str(entity.payload.get("text") or ""),
            "quote": str(entity.payload.get("quote") or ""),
        }
        for entity in found
    ]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    for rank, row in enumerate(rows, start=1):
        label = row["title"] or row["text"] or row["quote"]
        print(f"{rank}. {row['id']} [{row['kind']}] {label}")
    return 0


def _cmd_seed_conditions(args: argparse.Namespace) -> int:
    """Attach the curated condition vocabulary to a corpus."""
    from lise.vocabulary import seed_conditions

    with SqliteKernel(args.db) as kernel:
        report = seed_conditions(kernel, session_id=args.session, run_id=args.run_id)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_ground(args: argparse.Namespace) -> int:
    """Give corpus entities their ontology identity from a grounding artifact."""
    from lise import service
    from lise.grounding import load_terms, propose

    terms = load_terms(args.ontology)
    rows: list[dict[str, Any]] = []
    counts = {
        "grounded": 0,
        "would_ground": 0,
        "already": 0,
        "unmatched": 0,
        "ambiguous": 0,
        "conflict": 0,
    }
    with SqliteKernel(args.db) as kernel:
        corpus = kernel.corpus()
        if args.paper is not None:
            claims = corpus.claims_of(args.paper)
            targets = {
                link.dst_id
                for claim in claims
                for link in corpus.links_of(claim.id, rel="mentions")
            }
            found = [corpus.get(entity_id) for entity_id in sorted(targets)]
            entities = [
                entity for entity in found if entity is not None and entity.kind == "entity"
            ]
        else:
            entities = corpus.page(kind="entity", limit=args.limit)
        for entity in entities:
            names = [str(entity.payload.get("label") or "")]
            names.extend(str(alias) for alias in entity.payload.get("aliases") or ())
            row: dict[str, Any] = {
                "entity_id": entity.id,
                "label": str(entity.payload.get("label") or ""),
                "names": names,
            }
            if str(entity.payload.get("curie") or "").strip():
                row["status"] = "already"
                row["curie"] = str(entity.payload["curie"])
            else:
                term, status = propose(names, terms)
                if term is None:
                    row["status"] = status
                elif args.dry_run:
                    row["status"] = "would_ground"
                    row["curie"] = term.curie
                    row["ontology"] = term.ontology
                else:
                    try:
                        service.ground_entity(
                            kernel,
                            entity.id,
                            term.curie,
                            session_id=args.session,
                            run_id=args.run_id,
                            source=f"ontology:{term.ontology}",
                        )
                    except service.EntityConflictError as exc:
                        row["status"] = "conflict"
                        row["problem"] = str(exc)
                    else:
                        row["status"] = "grounded"
                        row["curie"] = term.curie
                        row["ontology"] = term.ontology
            counts[row["status"]] = counts.get(row["status"], 0) + 1
            rows.append(row)
    print(
        json.dumps(
            {
                "ontology": str(args.ontology),
                "terms": len(terms),
                "checked": len(rows),
                "counts": counts,
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def _cmd_mentions(args: argparse.Namespace) -> int:
    """Run deterministic mention extraction over one scope and print JSON."""
    try:
        scope = MentionScope(session_id=args.session, topic_id=args.topic, paper_id=args.paper)
        with SqliteKernel(args.db) as kernel:
            report = extract_mentions(kernel, scope, run_id=args.run_id)
    except ValidationError as exc:
        print(f"mentions: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cache_path(args: argparse.Namespace) -> Path:
    """Where the raw-response cache lives; defaults next to the corpus."""
    if args.cache is not None:
        return Path(args.cache)
    return Path(f"{args.db}.http-cache.db")


def _artifacts_path(args: argparse.Namespace) -> Path:
    """Where full texts and evidence artifacts live; defaults next to the corpus."""
    if args.artifacts is not None:
        return Path(args.artifacts)
    return Path(f"{args.db}.artifacts")


def _build_client(args: argparse.Namespace, *, max_bytes: int | None = None) -> HttpClient:
    """The HTTP client of a network command; tests replace this seam."""
    api_key = os.environ.get("LISE_NCBI_API_KEY", "")
    contact = args.mailto or os.environ.get("LISE_MAILTO", "")
    policies = default_policies(api_key)
    if max_bytes is None:
        return HttpClient(policies=policies, contact=contact, ncbi_api_key=api_key)
    # A bulk supplement fetch may be allowed files the default ceiling refuses.
    return HttpClient(policies=policies, contact=contact, ncbi_api_key=api_key, max_bytes=max_bytes)


def _llm_config(args: argparse.Namespace) -> LlmConfig:
    """Resolve the model, endpoint and key from flags and the environment."""
    model = args.model or os.environ.get("LISE_LLM_MODEL", "")
    if not model:
        raise ValidationError("model is required: pass --model or set LISE_LLM_MODEL")
    return LlmConfig(
        model=model,
        base_url=args.base_url or os.environ.get("LISE_LLM_BASE_URL", DEFAULT_BASE_URL),
        api_key=os.environ.get("LISE_LLM_API_KEY", ""),
        # A real paper is a long prompt: the 60 s default is enough for a smoke
        # test and not for a 40k-character article.
        timeout=getattr(args, "timeout", 60.0),
        # Some models think until the completion cap and return nothing at the
        # provider default; the cap has to be askable without editing the client.
        reasoning_effort=getattr(args, "reasoning_effort", None)
        or os.environ.get("LISE_LLM_REASONING_EFFORT", ""),
    )


def _build_llm_client(args: argparse.Namespace, cache: LlmCache) -> ExtractorClient:
    """Build the model client of a network command; tests replace this seam."""
    return OpenAiCompatibleClient(_llm_config(args), cache=cache, offline=args.offline)


def _adapters(client: HttpClient, cache: HttpCache) -> dict[str, SourceAdapter]:
    """Build every source adapter over one client and one cache."""
    from lise.ingest.sources import SOURCE_NAMES, build_adapter

    return {name: build_adapter(name, client, cache) for name in SOURCE_NAMES}


def _print_ingest_report(report: IngestReport, args: argparse.Namespace) -> None:
    """Print one ingest report the same way for network and local runs."""
    counts = report.counts()
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    else:
        summary = ", ".join(
            f"{name} {value}" for name, value in counts.items() if name != "requested"
        )
        print(f"run {report.run_id}: requested {report.requested}")
        print(f"{summary}; full texts {report.full_texts}; retractions {report.retractions}")
        for item in report.items:
            suffix = f"  {item.problem}" if item.problem else ""
            print(f"  {item.status:<10} {item.key}  {item.paper_id or '-'}{suffix}")
        print(f"freshness {report.freshness_sha256}")


def _cmd_ingest(args: argparse.Namespace) -> int:
    """Fetch identifiers into the corpus and print what happened to each."""
    from lise.ingest.pipeline import IngestPolicy
    from lise.ingest.records import parse_source_id

    if getattr(args, "file", None) is not None:
        return _cmd_ingest_local(args)
    for ident in args.id:
        try:
            local = parse_source_id(ident).scheme == "local"
        except ValueError:
            local = False
        if local:
            print("ingest: local identifiers need --file PATH", file=sys.stderr)
            return 2
    cache = HttpCache(_cache_path(args))
    artifacts = FileArtifactStore(_artifacts_path(args))
    client = _build_client(args)
    try:
        with SqliteKernel(args.db) as kernel:
            ingestor = Ingestor(
                kernel,
                artifacts,
                client=client,
                cache=cache,
                adapters=_adapters(client, cache),
                full_text_resolver=PmcFullTextResolver(
                    client,
                    allow_non_commercial=args.allow_non_commercial,
                    allow_unknown=args.allow_unknown_license,
                ),
            )
            report = ingestor.ingest(
                args.id,
                session_id=args.session,
                topic_id=args.topic,
                source=args.source,
                policy=IngestPolicy(
                    allow_non_commercial=args.allow_non_commercial,
                    allow_unknown_license=args.allow_unknown_license,
                    full_text=not args.no_full_text,
                    retraction_check=not args.no_retraction_check,
                    enrich_known=args.enrich_known,
                ),
            )
    finally:
        cache.close()
    _print_ingest_report(report, args)
    return 1 if report.counts().get("error") else 0


def _cmd_pool_init(args: argparse.Namespace) -> int:
    """Create an empty pool catalogue."""
    from lise.pool import init_pool

    try:
        init_pool(args.pool)
    except (OSError, ValueError) as exc:
        print(f"pool-init: {exc}", file=sys.stderr)
        return 1
    print(f"pool {args.pool}: schema ready")
    return 0


def _cmd_pool_build(args: argparse.Namespace) -> int:
    """Fill the pool from a Scimago table, an OpenAlex JSONL and PMC inventory."""
    from lise.pool import init_pool
    from lise.pool_build import (
        import_openalex,
        import_openalex_lines,
        import_pmc_inventory,
        import_scimago,
        import_topics,
        refresh_quartiles,
    )

    if args.limit is not None and args.limit < 1:
        print("pool-build: --limit must be at least 1", file=sys.stderr)
        return 2
    if not (args.topics or args.scimago or args.openalex or args.pmc_inventory):
        print(
            "pool-build: pass at least one of --topics, --scimago, --openalex, --pmc-inventory",
            file=sys.stderr,
        )
        return 2
    try:
        init_pool(args.pool)
        if args.topics:
            print(f"topics: {import_topics(args.topics, args.pool)}")
        if args.scimago:
            print(f"journals: {import_scimago(args.scimago, args.pool)}")
        if args.openalex:
            if str(args.openalex) == "-":
                print(f"works: {import_openalex_lines(sys.stdin, args.pool, limit=args.limit)}")
            else:
                print(f"works: {import_openalex(args.openalex, args.pool, limit=args.limit)}")
        if args.pmc_inventory:
            print(f"fulltext: {import_pmc_inventory(args.pmc_inventory, args.pool)}")
        print(f"quartiles: {refresh_quartiles(args.pool)}")
    except (EOFError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"pool-build: {exc}", file=sys.stderr)
        return 1
    return 0


def _cmd_pool_sync(args: argparse.Namespace) -> int:
    """Update the catalogue from a newer inventory or OpenAlex dump."""
    from lise.pool import init_pool
    from lise.pool_build import sync_openalex, sync_openalex_lines, sync_pmc_inventory

    if args.limit is not None and args.limit < 1:
        print("pool-sync: --limit must be at least 1", file=sys.stderr)
        return 2
    if (args.pmc_inventory is None) == (args.openalex is None):
        print("pool-sync: pass exactly one of --pmc-inventory, --openalex", file=sys.stderr)
        return 2
    if args.prune and args.pmc_inventory is None:
        print("pool-sync: --prune only applies to --pmc-inventory", file=sys.stderr)
        return 2
    if args.prune and args.limit is not None:
        print(
            "pool-sync: --prune needs the whole inventory; drop --limit",
            file=sys.stderr,
        )
        return 2
    try:
        init_pool(args.pool)
        if args.pmc_inventory is not None:
            report = sync_pmc_inventory(
                args.pmc_inventory, args.pool, prune=args.prune, limit=args.limit
            )
        elif str(args.openalex) == "-":
            report = sync_openalex_lines(sys.stdin, args.pool, limit=args.limit)
        else:
            report = sync_openalex(args.openalex, args.pool, limit=args.limit)
    except (EOFError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"pool-sync: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    summary = (
        f"{report.source}: seen {report.seen}; added {report.added}; "
        f"updated {report.updated}; unchanged {report.unchanged}; "
        f"stale {report.stale}; duplicate {report.duplicate}"
    )
    if report.source == "pmc-inventory":
        summary += f"; absent {report.absent}; pruned {report.pruned}"
        if report.truncated:
            summary += "; scan truncated, absence not checked"
    else:
        summary += f"; ranked {report.ranked}"
    print(summary)
    return 0


def _cmd_pool_query(args: argparse.Namespace) -> int:
    """Query the catalogue by domain, field, topic, quartile and year."""
    from lise.pool import Pool

    try:
        rows = Pool(args.pool).query(
            domain=args.domain,
            field=args.field,
            work_topic=args.work_topic,
            topic=args.topic,
            quartile=args.quartile,
            year_from=args.year_from,
            year_to=args.year_to,
            has_full_text=args.has_full_text,
            license_open=args.license_open,
            limit=args.limit,
            offset=args.offset,
        )
    except (OSError, ValueError) as exc:
        print(f"pool-query: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for row in rows:
            print(
                f"{row.get('quartile') or '-':<3} {row['year']} "
                f"{row['openalex_id']:<12} {row.get('doi') or '-'!s:<28} {row['title'][:70]}"
            )
    return 0


def _cmd_pool_get(args: argparse.Namespace) -> int:
    """Show one catalogue row by DOI, PMID, PMCID or OpenAlex id."""
    from lise.pool import Pool

    try:
        row = Pool(args.pool).get(args.id)
    except (OSError, ValueError) as exc:
        print(f"pool-get: {exc}", file=sys.stderr)
        return 1
    if row is None:
        print(f"pool-get: not found: {args.id}", file=sys.stderr)
        return 1
    print(json.dumps(row, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_pool_stats(args: argparse.Namespace) -> int:
    """Print catalogue counts."""
    from lise.pool import Pool

    try:
        stats = Pool(args.pool).stats()
    except (OSError, ValueError) as exc:
        print(f"pool-stats: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(stats, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _hydrate_artifacts(args: argparse.Namespace) -> FileArtifactStore:
    """The artifact store both doors of a hydration run write into."""
    return FileArtifactStore(
        _artifacts_path(args),
        compresslevel=resolve_profile(getattr(args, "profile", None)).artifact_compresslevel,
    )


def _hydrate_ingestor(
    kernel: SqliteKernel,
    args: argparse.Namespace,
    cache: HttpCache,
    client: HttpClient,
    artifacts: FileArtifactStore,
) -> Ingestor:
    """The pipeline a hydration run fetches through, wired like `ingest`."""
    return Ingestor(
        kernel,
        artifacts,
        client=client,
        cache=cache,
        adapters=_adapters(client, cache),
        full_text_resolver=PmcFullTextResolver(
            client,
            allow_non_commercial=args.allow_non_commercial,
            allow_unknown=args.allow_unknown_license,
        ),
    )


def _hydrate_pmc(
    kernel: SqliteKernel,
    args: argparse.Namespace,
    client: HttpClient,
    artifacts: FileArtifactStore,
) -> Any:
    """The bucket door: the importer `ingest-pmc` runs, for versioned rows."""
    from lise.ingest.license import LicensePolicy
    from lise.ingest.pmc_s3 import PmcOaImporter

    return PmcOaImporter(
        kernel,
        artifacts,
        client,
        policy=LicensePolicy(
            allow_non_commercial=args.allow_non_commercial,
            allow_unknown=args.allow_unknown_license,
        ),
    )


def _hydrate_policy(args: argparse.Namespace) -> Any:
    """What this run is allowed to do, from the same flags as `ingest`."""
    from lise.ingest.pipeline import IngestPolicy

    return IngestPolicy(
        allow_non_commercial=args.allow_non_commercial,
        allow_unknown_license=args.allow_unknown_license,
        full_text=not args.no_full_text,
        retraction_check=not args.no_retraction_check,
    )


def _print_hydration(report: Any, args: argparse.Namespace) -> int:
    """Print one hydration report; return the exit code its errors ask for."""
    counts = report.counts()
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    else:
        summary = ", ".join(f"{name} {value}" for name, value in counts.items())
        print(f"hydrate: {summary}")
        for candidate in report.candidates:
            route = candidate.identifier or "-"
            print(
                f"  {candidate.status:<18} {candidate.quartile or '-':<3} "
                f"{candidate.year} {route:<22} {candidate.title[:60]}"
            )
    return 1 if counts.get("error") else 0


def _hydration_plan(args: argparse.Namespace, kernel: SqliteKernel) -> Any:
    """The plan of a dry run, from the catalogue and the corpus as they are."""
    from lise.ingest.hydrate import HydrationQuery, HydrationReport, plan_hydration
    from lise.pool import Pool

    request = HydrationQuery(
        domain=args.domain,
        field=args.field,
        work_topic=args.work_topic,
        quartile=tuple(args.quartile or ()),
        year_from=args.year_from,
        year_to=args.year_to,
        has_full_text=args.has_full_text,
        license_open=args.license_open,
        limit=args.limit,
        offset=args.offset,
    )
    candidates = plan_hydration(Pool(args.pool), kernel.corpus(), request)
    return HydrationReport(run_id="", candidates=candidates)


def _hydration_resume_preview(args: argparse.Namespace, sidecar: Any) -> Any:
    """A dry run over a recorded run: what a resume would look at, nothing more."""
    from lise.ingest.hydrate import HydrationReport, candidate_of

    header = sidecar.get_run(args.resume)
    if header is None:
        raise ValueError(f"unknown hydration run {args.resume!r}")
    return HydrationReport(
        run_id=args.resume,
        candidates=tuple(candidate_of(item) for item in sidecar.items(args.resume)),
    )


def _cmd_hydrate(args: argparse.Namespace) -> int:
    """Attach catalogue rows to the corpus, skipping what it already holds."""
    from lise.ingest.bookmark import BookmarkQueue, bookmark_path
    from lise.ingest.hydrate import HydrationReport
    from lise.pool import Pool

    if args.chunk < 1:
        print("hydrate: --chunk must be at least 1", file=sys.stderr)
        return 2
    if args.resume is None and args.pool is None:
        print("hydrate: pass --pool PATH or --resume RUN_ID", file=sys.stderr)
        return 2
    if args.resume is None and args.session is None:
        print("hydrate: --session is required when starting a run", file=sys.stderr)
        return 2
    if args.resume is None and args.pool is not None and not args.pool.exists():
        print(f"hydrate: catalogue not found: {args.pool}", file=sys.stderr)
        return 2
    if args.resume is not None and not args.db.exists():
        print(f"hydrate: corpus not found: {args.db}", file=sys.stderr)
        return 2
    sidecar_path = args.queue or bookmark_path(args.db)
    if args.queue is None and not args.dry_run:
        _adopt_legacy_hydration_bookmark(args.db, sidecar_path)
    try:
        if args.resume is not None:
            if args.dry_run:
                if not sidecar_path.exists():
                    raise ValueError(f"unknown hydration run {args.resume!r}")
                sidecar = BookmarkQueue(sidecar_path, writable=False)
                try:
                    report = _hydration_resume_preview(args, sidecar)
                finally:
                    sidecar.close()
                return _print_hydration(report, args)
            return _run_resume(args, BookmarkQueue(sidecar_path))
        if args.dry_run and not args.db.exists():
            # A preview over a corpus that does not exist yet must not create it
            # and must not create it just to plan either.
            from lise.ingest.hydrate import HydrationQuery, plan_hydration

            request = HydrationQuery(
                domain=args.domain,
                field=args.field,
                work_topic=args.work_topic,
                quartile=tuple(args.quartile or ()),
                year_from=args.year_from,
                year_to=args.year_to,
                has_full_text=args.has_full_text,
                license_open=args.license_open,
                limit=args.limit,
                offset=args.offset,
            )
            planned = plan_hydration(Pool(args.pool), None, request)
            return _print_hydration(HydrationReport(run_id="", candidates=planned), args)
        if args.dry_run:
            with SqliteKernel(args.db) as kernel:
                report = _hydration_plan(args, kernel)
            return _print_hydration(report, args)
        return _run_hydration(args, BookmarkQueue(sidecar_path))
    except (OSError, ValueError, IngestError, sqlite3.Error) as exc:
        print(f"hydrate: {exc}", file=sys.stderr)
        return 1


def _run_hydration(args: argparse.Namespace, sidecar: Any) -> int:
    """Fetch the planned rows through the pipeline, recording the run."""
    from lise.ingest.hydrate import hydrate

    cache = HttpCache(_cache_path(args))
    client = _build_client(args)
    try:
        with SqliteKernel(args.db) as kernel:
            artifacts = _hydrate_artifacts(args)
            request = _hydration_plan(args, kernel)
            report = hydrate(
                request.candidates,
                ingestor=_hydrate_ingestor(kernel, args, cache, client, artifacts),
                session_id=args.session,
                topic_id=args.topic,
                policy=_hydrate_policy(args),
                queue=sidecar,
                run_id=args.run_id,
                chunk=args.chunk,
                pmc=_hydrate_pmc(kernel, args, client, artifacts),
            )
    finally:
        sidecar.close()
        cache.close()
    return _hint_and_print(report, args)


def _run_resume(args: argparse.Namespace, sidecar: Any) -> int:
    """Continue a recorded run from the sidecar and the corpus."""
    from lise.ingest.hydrate import resume_hydration

    cache = HttpCache(_cache_path(args))
    client = _build_client(args)
    try:
        with SqliteKernel(args.db) as kernel:
            artifacts = _hydrate_artifacts(args)
            try:
                report = resume_hydration(
                    sidecar,
                    args.resume,
                    ingestor=_hydrate_ingestor(kernel, args, cache, client, artifacts),
                    corpus=kernel.corpus(),
                    policy=_hydrate_policy(args),
                    chunk=args.chunk,
                    artifacts=artifacts,
                    pmc=_hydrate_pmc(kernel, args, client, artifacts),
                )
            except ValueError as exc:
                # A resume with a different licence policy is a refused usage,
                # like the same mismatch on the ingest-pmc bookmark.
                print(f"hydrate: {exc}", file=sys.stderr)
                return 2
    finally:
        sidecar.close()
        cache.close()
    return _hint_and_print(report, args)


def _hint_and_print(report: Any, args: argparse.Namespace) -> int:
    """Print the report and, for a run that can still move, its resume hint."""
    if report.run_id and not args.dry_run:
        print(f"resume with: lise hydrate --db {args.db} --resume {report.run_id}", file=sys.stderr)
    return _print_hydration(report, args)


def _cmd_fetch_supplements(args: argparse.Namespace) -> int:
    """Download the bytes of supplements the corpus already discovered."""
    import math

    from lise.ingest.license import LicensePolicy
    from lise.ingest.supplements import SupplementFetcher
    from lise.service import supplements_of

    if args.paper is None and not args.all:
        print("fetch-supplements: pass --paper ID or --all", file=sys.stderr)
        return 2
    if args.limit < 1:
        print("fetch-supplements: --limit must be at least 1", file=sys.stderr)
        return 2
    try:
        profile = resolve_profile(args.profile)
    except ValueError as exc:
        print(f"fetch-supplements: {exc}", file=sys.stderr)
        return 2
    if args.max_mb is not None:
        if not math.isfinite(args.max_mb) or args.max_mb <= 0:
            print("fetch-supplements: --max-mb must be a positive number", file=sys.stderr)
            return 2
        max_bytes = int(args.max_mb * 1024 * 1024)
    else:
        max_bytes = profile.max_supplement_bytes
    workers = args.workers if args.workers is not None else profile.fetch_workers
    try:
        with SqliteKernel(args.db) as kernel:
            if args.paper is not None:
                if kernel.corpus().get(args.paper) is None:
                    print(f"fetch-supplements: unknown paper {args.paper}", file=sys.stderr)
                    return 1
                rows = [
                    row
                    for row in supplements_of(kernel, args.paper)
                    if row["status"] in ("discovered", "error")
                ][: args.limit]
            else:
                rows = kernel.corpus().pending_supplements(limit=args.limit)
            fetcher = SupplementFetcher(
                kernel,
                FileArtifactStore(_artifacts_path(args)),
                # The client honours the same ceiling as the fetcher, or it
                # would refuse a file the caller explicitly allowed.
                _build_client(args, max_bytes=max_bytes + 1024 * 1024),
                policy=LicensePolicy(
                    allow_non_commercial=args.allow_non_commercial,
                    allow_unknown=args.allow_unknown_license,
                ),
                max_bytes=max_bytes,
            )
            run_id = f"supp-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}"
            report = fetcher.fetch(
                rows,
                run_id=run_id,
                kinds=args.kind,
                include_figures=args.include_figures,
                workers=max(1, workers),
            )
    except (OSError, ValueError, IngestError, sqlite3.Error) as exc:
        print(f"fetch-supplements: {exc}", file=sys.stderr)
        return 1
    counts = report.counts()
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    else:
        summary = ", ".join(f"{name} {value}" for name, value in counts.items())
        print(f"fetch-supplements: {summary}")
        for item in report.items:
            suffix = f"  {item.problem}" if item.problem else ""
            print(
                f"  {item.status:<16} {item.bytes:>9} {item.paper_id[:8]} {item.filename}{suffix}"
            )
    return 1 if counts.get("error") else 0


def _pmc_source(args: argparse.Namespace) -> dict[str, Any]:
    """How this run gets its versions, recorded so a resume can replay it."""
    if args.inventory is not None:
        return {"kind": "inventory", "path": str(args.inventory.resolve()), "limit": args.limit}
    return {"kind": "prefix", "prefix": args.prefix or "", "limit": args.limit}


def _pmc_versions(source: Mapping[str, Any], client: HttpClient) -> Iterable[str]:
    """The version stream of a recorded source: a file or a bucket listing."""
    from lise.ingest.pmc_s3 import list_article_prefixes, read_inventory

    kind = source.get("kind")
    if kind == "inventory":
        recorded = source.get("path")
        if not isinstance(recorded, str) or not recorded:
            raise ValueError("the recorded run has no inventory path")
        return read_inventory(Path(recorded))
    if kind == "prefix":
        limit = source.get("limit")
        if not isinstance(limit, int) or limit < 1:
            # A recorded prefix run always has a bound; without one a corrupt
            # header would turn a resume into a listing of the whole bucket.
            raise ValueError("the recorded run has no listing limit")
        return list_article_prefixes(client, prefix=str(source.get("prefix") or ""), limit=limit)
    raise ValueError("the recorded run has no readable source")


def _adopt_legacy_bookmark(db: Path, path: Path) -> None:
    """Copy the pre-4 import sidecar into the one bookmark file on first use.

    Before version 4 the import bookmark lived in its own file. The old file is
    the only record of a killed run, so it is read and never rewritten; the copy
    is idempotent, and a second run finds the rows already there.
    """
    from lise.ingest.bookmark import BookmarkQueue

    legacy = Path(f"{db}.ingest-pmc.db")
    if legacy == path or not legacy.exists():
        return
    opener = BookmarkQueue(path)
    try:
        opener.absorb(legacy)
    finally:
        opener.close()


def _adopt_legacy_hydration_bookmark(db: Path, path: Path) -> None:
    """Copy the pre-4 hydration sidecar into the one bookmark file on first use.

    The old file is the only record of a killed run, so it is read and never
    rewritten; the copy is idempotent, and a second run finds the rows already
    there.
    """
    from lise.ingest.bookmark import BookmarkQueue

    legacy = Path(f"{db}.hydrate.db")
    if legacy == path or not legacy.exists():
        return
    opener = BookmarkQueue(path)
    try:
        opener.absorb(legacy)
    finally:
        opener.close()


def _cmd_ingest_pmc(args: argparse.Namespace) -> int:
    """Import PMC Open Access versions from the public S3 bucket."""
    from lise.ingest.bookmark import KIND_PMC, BookmarkQueue, bookmark_path
    from lise.ingest.license import LicensePolicy
    from lise.ingest.pmc_s3 import PmcOaImporter, count_versions

    def usage(problem: str) -> int:
        print(f"ingest-pmc: {problem}", file=sys.stderr)
        return 2

    if args.chunk < 1:
        return usage("--chunk must be at least 1")
    if args.limit is not None and args.limit < 1:
        return usage("--limit must be at least 1")
    if args.resume is not None:
        if (
            args.run_id is not None
            or args.inventory is not None
            or args.prefix
            or args.limit is not None
        ):
            return usage(
                "--resume replays the recorded source; drop --inventory, --prefix, "
                "--limit and --run-id"
            )
    elif args.inventory is None and args.limit is None:
        return usage(
            "pass --inventory PATH or --limit N; an unbounded listing of the whole "
            "bucket is not a run"
        )
    elif not args.session and not args.dry_run:
        return usage("--session is required unless --resume names a recorded run")

    try:
        profile = resolve_profile(args.profile)
    except ValueError as exc:
        return usage(str(exc))

    path = args.queue if args.queue is not None else bookmark_path(args.db)
    if args.queue is None and not args.dry_run:
        _adopt_legacy_bookmark(args.db, path)
    queue: BookmarkQueue | None = None
    try:
        header: dict[str, Any] | None = None
        if args.resume is not None:
            if not path.exists():
                print(
                    f"ingest-pmc: unknown run {args.resume!r}: no bookmark at {path}",
                    file=sys.stderr,
                )
                return 1
            queue = BookmarkQueue(path, writable=not args.dry_run)
            header = queue.get_run(args.resume)
            if header is None:
                print(f"ingest-pmc: unknown run {args.resume!r}", file=sys.stderr)
                return 1
        elif args.dry_run:
            # A dry run must not create a bookmark; an existing one for the
            # named run is exactly what makes the count honest.
            if args.run_id is not None and path.exists():
                queue = BookmarkQueue(path, writable=False)
                header = queue.get_run(args.run_id)
                if header is not None and dict(header["source"]) != _pmc_source(args):
                    return usage(
                        f"run {args.run_id!r} was recorded for another source;"
                        " pass a new --run-id or use --resume"
                    )
        else:
            queue = BookmarkQueue(path)
        source = dict(header["source"]) if header is not None else _pmc_source(args)
        options = (
            dict(header["options"])
            if header is not None
            else {
                "allow_non_commercial": bool(args.allow_non_commercial),
                "allow_unknown_license": bool(args.allow_unknown_license),
            }
        )
        allow_non_commercial = bool(options.get("allow_non_commercial"))
        allow_unknown_license = bool(options.get("allow_unknown_license"))
        if header is not None and args.allow_non_commercial and not allow_non_commercial:
            return usage("--allow-non-commercial contradicts the recorded run; start a new run")
        if header is not None and args.allow_unknown_license != allow_unknown_license:
            return usage("--allow-unknown-license contradicts the recorded run; start a new run")
        if header is not None and args.session and args.session != str(header["session_id"]):
            return usage(
                f"run {header['run_id']!r} was recorded for session {header['session_id']!r}"
            )
        session = str(header["session_id"]) if header is not None else str(args.session or "")
        run_id = args.resume or args.run_id or "pmc-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        limit = source.get("limit") if isinstance(source.get("limit"), int) else None
        client = _build_client(args)
        versions = _pmc_versions(source, client)
        if args.dry_run:
            counts = count_versions(
                versions, queue=queue, run_id=run_id, limit=limit, chunk=args.chunk
            )
            payload = {"run_id": run_id, "source": source, "options": options, **counts}
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
            else:
                retries = (
                    f" (including {counts['retryable']} recorded failure(s))"
                    if counts.get("retryable")
                    else ""
                )
                print(
                    f"run {run_id}: source has {counts['versions']} version(s); "
                    f"recorded {counts['recorded']}; to request {counts['todo']}{retries}"
                )
            return 0
        if queue is None:  # a writing run always has a bookmark
            raise ValidationError("a writing ingest run needs its bookmark queue")
        queue.create_run(run_id, kind=KIND_PMC, session_id=session, source=source, options=options)
        # The printed command must work as printed, including a custom bookmark.
        queue_flag = f" --queue {args.queue}" if args.queue is not None else ""
        recorded_flags = " --allow-unknown-license" if allow_unknown_license else ""
        print(
            f"resume with: lise ingest-pmc --db {args.db}{queue_flag}"
            f"{recorded_flags} --resume {run_id}",
            file=sys.stderr,
        )
        artifacts = FileArtifactStore(
            _artifacts_path(args), compresslevel=profile.artifact_compresslevel
        )
        with SqliteKernel(args.db) as kernel:
            importer = PmcOaImporter(
                kernel,
                artifacts,
                client,
                policy=LicensePolicy(
                    allow_non_commercial=allow_non_commercial,
                    allow_unknown=allow_unknown_license,
                ),
            )
            workers = args.workers if args.workers is not None else profile.fetch_workers
            report = importer.import_versions(
                versions,
                session_id=session,
                run_id=run_id,
                limit=limit,
                workers=max(1, workers),
                queue=queue,
                chunk=args.chunk,
            )
    except (OSError, ValueError, IngestError, sqlite3.DatabaseError) as exc:
        print(f"ingest-pmc: {exc}", file=sys.stderr)
        return 1
    finally:
        if queue is not None:
            queue.close()
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    else:
        recorded = (
            f"; already recorded {report.skipped_recorded}" if report.skipped_recorded else ""
        )
        print(
            f"run {report.run_id}: requested {report.requested}; "
            f"attached {report.attached}; known {report.known}{recorded}; "
            f"skipped retracted {report.skipped_retracted}, license {report.skipped_license}, "
            f"incomplete {report.skipped_incomplete}, not found {report.not_found}; "
            f"failed {report.failed}"
        )
    # Like the other ingest commands: a run with a real failure is not a success.
    return 1 if report.failed else 0


def _cmd_ingest_pdf(args: argparse.Namespace) -> int:
    """Import one researcher-owned PDF through an external parser."""
    from lise.ingest.pdf import default_parser, import_pdf

    try:
        raw = args.file.read_bytes()
    except OSError as exc:
        print(f"ingest-pdf: cannot read {args.file}: {exc}", file=sys.stderr)
        return 1
    artifacts = FileArtifactStore(_artifacts_path(args))
    try:
        with SqliteKernel(args.db) as kernel:
            item = import_pdf(
                kernel,
                artifacts,
                pdf=raw,
                filename=args.file.name,
                session_id=args.session,
                license=args.license,
                parser=args.parser,
                endpoint=args.endpoint,
                parser_fn=default_parser(args.parser),
                title=args.title or "",
                authors=tuple(args.author or ()),
                year=args.year,
                topic_id=getattr(args, "topic", None),
                run_id=args.run_id,
            )
    except (ValueError, OSError, sqlite3.DatabaseError) as exc:
        print(f"ingest-pdf: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(item.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    elif item.ok:
        print(f"attached {item.paper_id} from {args.file.name}")
    else:
        print(f"ingest-pdf: {item.problem}", file=sys.stderr)
    return 0 if item.ok else 1


def _cmd_ingest_bibtex(args: argparse.Namespace) -> int:
    """Import a BibTeX library, picking up matching PDFs next to it."""
    from lise.ingest.bibtex import import_bibtex

    try:
        raw = args.file.read_bytes()
    except OSError as exc:
        print(f"ingest-bibtex: cannot read {args.file}: {exc}", file=sys.stderr)
        return 1
    artifacts = FileArtifactStore(_artifacts_path(args))
    directory = args.pdf_dir or args.file.parent
    try:
        with SqliteKernel(args.db) as kernel:
            items = import_bibtex(
                kernel,
                artifacts,
                text=raw,
                session_id=args.session,
                pdf_dir=directory,
                license=args.license or "",
                parser=args.parser,
                endpoint=args.endpoint or "",
                topic_id=getattr(args, "topic", None),
                run_id=args.run_id,
            )
    except (ValueError, OSError, sqlite3.DatabaseError) as exc:
        print(f"ingest-bibtex: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(
            json.dumps(
                [item.as_dict() for item in items], ensure_ascii=False, indent=2, sort_keys=True
            )
        )
    else:
        for item in items:
            note = item.problem or "ok"
            print(f"{item.key}: {item.paper_id or '-'} {note}")
    return 1 if any(not item.ok for item in items) else 0


def _cmd_ingest_local(args: argparse.Namespace) -> int:
    """Import one caller-supplied text file without ever building a client."""
    from lise.ingest.pipeline import IngestPolicy, LocalText
    from lise.ingest.records import parse_source_id

    def usage(problem: str) -> int:
        print(f"ingest: {problem}", file=sys.stderr)
        return 2

    if len(args.id) != 1:
        return usage("--file needs exactly one --id")
    try:
        sid = parse_source_id(args.id[0])
    except ValueError as exc:
        return usage(str(exc))
    if sid.scheme != "local":
        return usage(f"--file needs a local: identifier, not {sid.scheme}")
    if args.source or args.enrich_known or args.no_full_text:
        return usage("--file cannot be combined with --source, --enrich-known or --no-full-text")
    if not args.title or not args.title.strip():
        return usage("--title is required with --file")
    if not args.author or not any(author.strip() for author in args.author):
        return usage("--author is required with --file")
    if args.year is None:
        return usage("--year is required with --file")
    try:
        text = args.file.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"ingest: cannot read {args.file}: {exc}", file=sys.stderr)
        return 1
    artifacts = FileArtifactStore(_artifacts_path(args))
    with SqliteKernel(args.db) as kernel:
        ingestor = Ingestor(kernel, artifacts, client=None)
        report = ingestor.ingest_local(
            [
                LocalText(
                    identifier=sid.key,
                    text=text,
                    title=args.title,
                    authors=tuple(args.author),
                    year=args.year,
                    license=args.license or "",
                    published_at=args.published_at or "",
                )
            ],
            session_id=args.session,
            topic_id=args.topic,
            policy=IngestPolicy(
                allow_non_commercial=args.allow_non_commercial,
                allow_unknown_license=args.allow_unknown_license,
            ),
        )
    _print_ingest_report(report, args)
    return 1 if report.counts().get("error") else 0


def _cmd_refresh(args: argparse.Namespace) -> int:
    """Recheck the retraction state of the corpus and print the report."""
    cache = HttpCache(_cache_path(args))
    artifacts = FileArtifactStore(_artifacts_path(args))
    client = _build_client(args)
    try:
        with SqliteKernel(args.db) as kernel:
            watcher = RetractionWatcher(_adapters(client, cache))
            report = watcher.recheck(
                kernel,
                session_id=args.session,
                artifacts=artifacts,
                max_age_seconds=args.max_age_days * 86400,
                limit=args.limit,
            )
    finally:
        cache.close()
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(
            f"scanned {report.scanned}; checked {report.checked};"
            f" retracted {report.retracted}; clean {report.clean}; unknown {report.unknown}"
        )
        for paper_id, action in report.actions:
            print(f"  {action:<16} {paper_id}")
    return 0


def _cmd_cache(args: argparse.Namespace) -> int:
    """Inspect or purge the persistent HTTP cache."""
    if args.cache is None and args.db is None:
        print("cache needs --cache or --db", file=sys.stderr)
        return 2
    cache_path = Path(args.cache) if args.cache is not None else _cache_path(args)
    with HttpCache(cache_path) as cache:
        removed = cache.purge_expired() if args.purge_expired else 0
        stats = cache.stats()
    if args.json:
        print(json.dumps({**stats, "removed": removed, "path": str(cache_path)}, indent=2))
    else:
        print(
            f"{cache_path}: {stats['entries']} entries, {stats['bytes']} bytes,"
            f" {stats['expired']} expired"
        )
        if args.purge_expired:
            print(f"removed {removed} expired entries")
    return 0


def _cmd_pack_export(args: argparse.Namespace) -> int:
    """Write a knowledge pack of the scoped corpus."""
    artifacts = FileArtifactStore(args.artifacts) if args.artifacts is not None else None
    with SqliteKernel(args.db) as kernel:
        manifest = export_pack(
            kernel,
            args.out,
            topic_id=args.topic,
            session_id=args.session,
            artifact_store=artifacts,
        )
    counts = ", ".join(f"{kind} {count}" for kind, count in manifest.counts.items())
    print(f"{args.out}: {manifest.format_version}, {counts}, merkle {manifest.merkle_sha256[:12]}")
    return 0


def _cmd_pack_verify(args: argparse.Namespace) -> int:
    """Check a pack without importing it; a broken pack is exit code 1."""
    artifacts = FileArtifactStore(args.artifacts) if args.artifacts is not None else None
    verification = verify_pack(
        args.pack, artifact_store=artifacts, require_artifacts=args.require_artifacts
    )
    if verification.valid:
        print(f"{args.pack}: valid, merkle {verification.manifest.merkle_sha256[:12]}")
        return 0
    print(f"{args.pack}: invalid", file=sys.stderr)
    for problem in verification.problems:
        print(f"  {problem}", file=sys.stderr)
    return 1


def _cmd_pack_import(args: argparse.Namespace) -> int:
    """Import a pack in one transaction and report what it wrote."""
    artifacts = FileArtifactStore(args.artifacts) if args.artifacts is not None else None
    with SqliteKernel(args.db) as kernel:
        report = import_pack(
            kernel,
            args.pack,
            artifact_store=artifacts,
            verify_quotes=not args.no_verify_quotes,
        )
    imported = ", ".join(f"{kind} {count}" for kind, count in report.imported.items()) or "nothing"
    print(
        f"{args.pack}: imported {imported}; links {report.links};"
        f" artifacts {report.artifacts}; quotes checked {report.quotes_checked}"
    )
    return 0


def _cmd_pack_build(args: argparse.Namespace) -> int:
    """Build a deterministic corpus pack from a local literature lake."""
    try:
        report = build_pack(
            domain=args.domain,
            lake=args.lake,
            query=args.query,
            limit=args.limit,
            out=args.out,
            ontology=args.ontology,
            artifacts_dir=args.artifacts,
            license_allow=args.license_allow,
        )
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"pack-build: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    skipped = ", ".join(f"{reason} {count}" for reason, count in report.skipped.items()) or "none"
    print(
        f"{args.out}: selected {report.selected}; papers {report.written_papers};"
        f" artifacts {report.written_artifacts}; skipped {skipped}; sha256 {report.sha256[:12]}"
    )
    return 0


def _cmd_pack_fetch(args: argparse.Namespace) -> int:
    """Fetch a release pack and install it only after its digest matches."""
    try:
        report = fetch_pack(
            args.name,
            out_dir=args.out,
            base_url=args.base_url,
            checksums_url=args.checksums,
            sha256=args.sha256,
        )
    except (OSError, ValueError) as exc:
        print(f"pack-fetch: {exc}", file=sys.stderr)
        return 1
    print(f"{report.name}: {report.path} sha256 {report.sha256}")
    return 0


def _cmd_sources(args: argparse.Namespace) -> int:
    """List the sources L0 can ingest from and their host policies."""
    from lise.ingest.sources import SOURCE_NAMES

    if args.json:
        print(
            json.dumps(
                {
                    "sources": list(SOURCE_NAMES),
                    "hosts": [
                        {
                            "host": policy.host,
                            "min_interval": policy.min_interval,
                            "retries": policy.retries,
                            "timeout": policy.timeout,
                        }
                        for policy in DEFAULT_POLICIES
                    ],
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0
    print("sources: " + ", ".join(SOURCE_NAMES))
    for policy in DEFAULT_POLICIES:
        print(
            f"  {policy.host:<28} pacing {policy.min_interval:.2f}s"
            f"  retries {policy.retries}  timeout {policy.timeout:.0f}s"
        )
    return 0


def _cmd_hypotheses(args: argparse.Namespace) -> int:
    """Rank structural hypotheses from the corpus; optionally materialize them."""
    from lise.hypotheses import generate_candidates, materialize_candidates

    try:
        for flag, value in (
            ("--min-support", args.min_support),
            ("--top-k", args.top_k),
            ("--max", args.max),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValidationError(f"{flag} must be a positive integer")
        if args.create and args.json:
            raise ValidationError("--json cannot be combined with --create")
        if args.create and not args.session:
            raise ValidationError("--session is required with --create")
        with SqliteKernel(args.db) as kernel:
            result = generate_candidates(
                kernel,
                domain=args.domain,
                topic_id=args.topic,
                min_support=args.min_support,
                top_k_per_cell=args.top_k,
                max_candidates=args.max,
            )
            if args.create:
                for row in materialize_candidates(
                    kernel,
                    result["candidates"],
                    session_id=args.session,
                    topic_id=args.topic,
                    run_id=args.run_id,
                ):
                    state = "created" if row["created"] else "known"
                    print(f"{row['dedupe_key']} {state} {row['hypothesis_id']}")
                return 0
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
            return 0
        for rank, candidate in enumerate(result["candidates"], 1):
            print(
                f"{rank}. {candidate['score']:.4f} {candidate['kind']}"
                f" {candidate['dedupe_key']} {candidate['text']}"
            )
        return 0
    except ValidationError as exc:
        print(str(exc), file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    """Build the lise parser; only sources, score-facets and eval arena need no --db."""
    parser = argparse.ArgumentParser(prog="lise", description="Provenance-checked research corpus")
    parser.add_argument("--version", action="version", version=f"lise {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, handler: Callable[[argparse.Namespace], int]) -> argparse.ArgumentParser:
        command = commands.add_parser(name)
        command.add_argument("--db", required=True, type=Path)
        command.set_defaults(handler=handler)
        return command

    add("init", _cmd_init)

    setup = commands.add_parser("setup", help="prepare a local data directory and config")
    setup.add_argument("--data-dir", type=Path, dest="data_dir")
    setup.add_argument("--model")
    setup.add_argument("--base-url", dest="base_url")
    setup.add_argument("--api-key-env", dest="api_key_env")
    setup.add_argument("--lang", choices=("ru", "en"))
    setup.add_argument("--pack", type=Path)
    checks = setup.add_mutually_exclusive_group()
    checks.add_argument("--check-model", action="store_true", dest="check_model", default=False)
    checks.add_argument("--no-check-model", action="store_false", dest="check_model")
    setup.add_argument("--json", action="store_true")
    setup.set_defaults(handler=_cmd_setup)

    add("topics", _cmd_topics)

    decisions = add("decisions", _cmd_decisions)
    target = decisions.add_mutually_exclusive_group()
    target.add_argument("--run", help="run whose journal to print")
    target.add_argument("--citation", help="trace every decision about one citation token")
    decisions.add_argument(
        "--stage",
        choices=(
            "retrieve",
            "screen",
            "rank",
            "extract",
            "verify",
            "select",
        ),
    )
    decisions.add_argument("--json", action="store_true")

    question = commands.add_parser("question", help="research questions and answer versions")
    question.add_argument("--db", required=True, type=Path)
    question_actions = question.add_subparsers(dest="question_action", required=True)

    q_create = question_actions.add_parser("create", help="create a question idempotently")
    q_create.add_argument("--text", required=True)
    q_create.add_argument("--domain", default="biomed")
    q_create.add_argument("--topic-id", dest="topic_id", default="")
    q_create.add_argument("--created-by", dest="created_by", default="agent")
    q_create.add_argument("--json", action="store_true")
    q_create.set_defaults(handler=_cmd_question)

    q_list = question_actions.add_parser("list", help="list questions")
    q_list.add_argument("--limit", type=int, default=50)
    q_list.add_argument("--json", action="store_true")
    q_list.set_defaults(handler=_cmd_question)

    q_show = question_actions.add_parser("show", help="show one question")
    q_show.add_argument("--id", required=True)
    q_show.add_argument("--versions", action="store_true")
    q_show.add_argument("--json", action="store_true")
    q_show.set_defaults(handler=_cmd_question)

    q_answer = question_actions.add_parser("answer", help="append an answer version")
    q_answer.add_argument("--id", required=True)
    q_answer.add_argument("--from-run", dest="from_run")
    q_answer.add_argument("--answer", default="{}")
    q_answer.add_argument("--cited-token", dest="cited_token", action="append")
    q_answer.add_argument("--corpus-state", dest="corpus_state", default="[]")
    q_answer.add_argument("--config-state", dest="config_state")
    q_answer.add_argument("--note", default="")
    q_answer.add_argument("--json", action="store_true")
    q_answer.set_defaults(handler=_cmd_question)

    q_diff = question_actions.add_parser("diff", help="explain one answer change by cause")
    q_diff.add_argument("--id", required=True)
    q_diff.add_argument("--from", dest="from_version", type=int, required=True)
    q_diff.add_argument("--to", dest="to_version", type=int, required=True)
    q_diff.add_argument("--json", action="store_true")
    q_diff.set_defaults(handler=_cmd_question)

    listing = add("list", _cmd_list)
    listing.add_argument("--topic")
    listing.add_argument("--session")
    listing.add_argument("--kind")
    listing.add_argument("--limit", type=int, default=50)
    paging = listing.add_mutually_exclusive_group()
    paging.add_argument("--offset", type=int, default=0)
    paging.add_argument("--before-id", help="continue after this entity id")
    listing.add_argument("--published-before", help="only entities published before this ISO date")

    show = add("show", _cmd_show)
    show.add_argument("entity_id")
    show.add_argument("--artifacts", type=Path, help="check the evidence quotes against this store")

    bib = add("bibtex", _cmd_bibtex)
    bib.add_argument("--topic")
    bib.add_argument("--session")
    bib.add_argument("--out", type=Path)
    bib.add_argument("--limit", type=int, default=500)

    audit = add("audit", _cmd_audit)
    audit.add_argument("--limit", type=int, default=20)

    check = add("check", _cmd_check)
    check.add_argument("hypothesis_id")
    check.add_argument("--artifacts", type=Path)
    # Verification against the artifact is the point of the check, not an
    # option: --no-require-artifacts reads an inherited corpus without claiming
    # its quotes were ever checked.
    check.add_argument("--require-artifacts", action=argparse.BooleanOptionalAction, default=True)
    check.add_argument("--require-edge-provenance", action="store_true")

    contradictions = add("contradictions", _cmd_contradictions)
    contradictions.add_argument("--hypothesis", required=True, dest="hypothesis_id")

    deltas = add("deltas", _cmd_deltas)
    deltas.add_argument("--topic")
    deltas.add_argument("--limit", type=int, default=None)
    deltas.add_argument("--format", choices=("json", "table"), default="json")

    novelty_cmd = add("novelty", _cmd_novelty)
    novelty_cmd.add_argument("--claim", required=True)
    novelty_cmd.add_argument("--as-of", help="cutoff date; defaults to the claim's paper")
    novelty_cmd.add_argument("--limit", type=int, default=20)
    novelty_cmd.add_argument("--variants", type=int, default=3)
    novelty_cmd.add_argument("--cache", type=Path)
    novelty_cmd.add_argument("--model")
    novelty_cmd.add_argument("--base-url")
    novelty_cmd.add_argument("--timeout", type=float, default=60.0)
    novelty_cmd.add_argument("--reasoning-effort", dest="reasoning_effort")
    novelty_cmd.add_argument("--offline", action="store_true")

    investigate_cmd = add("investigate", _cmd_investigate)
    investigate_cmd.add_argument("--hypothesis", required=True)
    investigate_cmd.add_argument("--falsification", type=Path, help="JSON printed by lise falsify")
    investigate_cmd.add_argument("--artifacts", type=Path)
    investigate_cmd.add_argument(
        "--require-artifacts", action=argparse.BooleanOptionalAction, default=True
    )
    investigate_cmd.add_argument("--json", action="store_true")
    investigate_cmd.add_argument("--out", type=Path)

    # A pure offline command: no corpus, hence no --db.
    score_facets = commands.add_parser("score-facets", help="score one golden facet case")
    score_facets.add_argument("--golden", required=True, type=Path)
    score_facets.add_argument("--case", required=True)
    score_facets.add_argument("--batch", required=True, type=Path)
    score_facets.add_argument("--coverage", action="store_true")
    score_facets.add_argument("--no-extra", action="store_false", dest="include_extra")
    score_facets.add_argument("--match-quotes", choices=QUOTE_MATCH_MODES, default="exact")
    score_facets.set_defaults(handler=_cmd_score_facets)

    # Offline reports: corpus needs a database, arena only reads JSON files.
    eval_cmd = commands.add_parser("eval", help="offline corpus and arena reports")
    eval_commands = eval_cmd.add_subparsers(dest="eval_command", required=True)
    eval_corpus = eval_commands.add_parser("corpus", help="measure one corpus scope; prints JSON")
    eval_corpus.add_argument("--db", required=True, type=Path)
    eval_scope = eval_corpus.add_mutually_exclusive_group(required=True)
    eval_scope.add_argument("--session")
    eval_scope.add_argument("--topic")
    eval_corpus.add_argument("--artifacts", type=Path)
    eval_corpus.add_argument("--cutoff")
    eval_corpus.set_defaults(handler=_cmd_eval_corpus)

    eval_tokens = eval_commands.add_parser(
        "tokens", help="sum the token usage of named runs; price is not computed"
    )
    eval_tokens.add_argument("--db", required=True, type=Path)
    eval_tokens.add_argument("--run-id", action="append", required=True, dest="run_id")
    eval_tokens.set_defaults(handler=_cmd_eval_tokens)

    eval_arena = eval_commands.add_parser(
        "arena", help="compare two batch directories; prints JSON"
    )
    eval_arena.add_argument("--golden", required=True, type=Path)
    eval_arena.add_argument("--a", required=True, type=Path)
    eval_arena.add_argument("--b", type=Path)
    eval_arena.add_argument("--no-extra", action="store_false", dest="include_extra")
    eval_arena.add_argument("--match-quotes", choices=QUOTE_MATCH_MODES, default="exact")
    eval_arena.set_defaults(handler=_cmd_eval_arena)

    extract = add("extract", _cmd_extract)
    extract.add_argument("--input", required=True, type=Path)
    extract.add_argument("--artifacts", type=Path)

    extract_claims = add("extract-claims", _cmd_extract_claims)
    extract_claims.add_argument("--paper", required=True)
    extract_claims.add_argument("--session", required=True)
    extract_claims.add_argument("--topic")
    extract_claims.add_argument("--run-id")
    extract_claims.add_argument("--artifacts", type=Path)
    extract_claims.add_argument("--out", type=Path)
    # A paraphrased quote must not erase the verified claims of a paper, so the
    # lossy mode is the default and all-or-nothing is the flag.
    extract_claims.add_argument(
        "--salvage",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="keep the claims that validate and report the rejected ones by index"
        " (--no-salvage refuses the whole batch)",
    )
    extract_claims.add_argument("--cache", type=Path)
    extract_claims.add_argument("--model")
    extract_claims.add_argument("--base-url")
    extract_claims.add_argument("--timeout", type=float, default=60.0)
    extract_claims.add_argument("--reasoning-effort", dest="reasoning_effort")

    falsify_cmd = add("falsify", _cmd_falsify)
    falsify_cmd.add_argument("--hypothesis", required=True)
    falsify_cmd.add_argument(
        "--limit", type=int, default=20, help="candidate claims from the index"
    )
    falsify_cmd.add_argument(
        "--record", action="store_true", help="keep the report as an artifact and one audit row"
    )
    falsify_cmd.add_argument(
        "--artifacts", type=Path, help="artifact directory; defaults to <db>.artifacts"
    )
    falsify_cmd.add_argument("--run-id", help="run manifest id to attribute the record to")
    falsify_cmd.add_argument("--cache", type=Path)
    falsify_cmd.add_argument("--model")
    falsify_cmd.add_argument("--base-url")
    falsify_cmd.add_argument("--timeout", type=float, default=60.0)
    falsify_cmd.add_argument("--reasoning-effort", dest="reasoning_effort")
    falsify_cmd.add_argument("--offline", action="store_true")

    verify_cmd = add("verify-claims", _cmd_verify_claims)
    verify_cmd.add_argument("--paper", required=True)
    verify_cmd.add_argument(
        "--batch",
        action="store_true",
        help="ask about the whole paper in one model call instead of one call per claim",
    )
    verify_cmd.add_argument("--limit", type=int, default=200)
    verify_cmd.add_argument("--cache", type=Path)
    verify_cmd.add_argument("--model")
    verify_cmd.add_argument("--base-url")
    verify_cmd.add_argument("--timeout", type=float, default=60.0)
    verify_cmd.add_argument("--reasoning-effort", dest="reasoning_effort")
    verify_cmd.add_argument("--offline", action="store_true")

    attempts_cmd = add("attempts", _cmd_attempts)
    attempts_cmd.add_argument("--hypothesis", required=True)
    attempts_cmd.add_argument("--artifacts", type=Path)
    attempts_cmd.add_argument("--limit", type=int, default=50)

    select_evidence = add("select-evidence", _cmd_select_evidence)
    select_evidence.add_argument("--hypothesis", required=True)
    select_evidence.add_argument("--paper", required=True)
    select_evidence.add_argument("--session", required=True)
    select_evidence.add_argument("--question", help="override the hypothesis text")
    select_evidence.add_argument("--run-id")
    select_evidence.add_argument("--cache", type=Path)
    select_evidence.add_argument("--model")
    select_evidence.add_argument("--base-url")
    select_evidence.add_argument("--timeout", type=float, default=60.0)
    select_evidence.add_argument("--reasoning-effort", dest="reasoning_effort")
    select_evidence.add_argument("--offline", action="store_true")
    extract_claims.add_argument("--offline", action="store_true")

    seed_conditions = add("seed-conditions", _cmd_seed_conditions)
    seed_conditions.add_argument("--session", required=True)
    seed_conditions.add_argument("--run-id")

    ground = add("ground", _cmd_ground)
    ground.add_argument("--ontology", required=True, type=Path, help="grounding artifact (JSON)")
    ground.add_argument("--paper", help="only entities mentioned by this paper")
    ground.add_argument("--session", required=True)
    ground.add_argument("--run-id")
    ground.add_argument("--limit", type=int, default=500)
    ground.add_argument("--dry-run", action="store_true")

    hypotheses_cmd = add("hypotheses", _cmd_hypotheses)
    hypotheses_cmd.add_argument("--domain", default="biomed")
    hypotheses_cmd.add_argument("--topic")
    hypotheses_cmd.add_argument("--min-support", type=int, default=2)
    hypotheses_cmd.add_argument("--top-k", type=int, default=3)
    hypotheses_cmd.add_argument("--max", type=int, default=100)
    hypotheses_cmd.add_argument("--create", action="store_true")
    hypotheses_cmd.add_argument("--session")
    hypotheses_cmd.add_argument("--run-id")
    hypotheses_cmd.add_argument("--json", action="store_true")

    find = add("find", _cmd_find)
    find.add_argument("--query", required=True, help="words to search for; no model is called")
    find.add_argument("--kind", choices=("claim", "paper"), default="claim")
    find.add_argument("--paper", help="restrict claims to one paper id")
    find.add_argument("--limit", type=int, default=10)
    find.add_argument("--json", action="store_true")

    mentions = add("mentions", _cmd_mentions)
    mentions_scope = mentions.add_mutually_exclusive_group(required=True)
    mentions_scope.add_argument("--session")
    mentions_scope.add_argument("--topic")
    mentions_scope.add_argument("--paper")
    mentions.add_argument("--run-id")

    ingest = add("ingest", _cmd_ingest)
    ingest.add_argument("--id", action="append", required=True, dest="id")
    ingest.add_argument("--session", required=True)
    ingest.add_argument("--topic")
    ingest.add_argument("--source")
    ingest.add_argument("--file", type=Path)
    ingest.add_argument("--title")
    ingest.add_argument("--author", action="append")
    ingest.add_argument("--year", type=int)
    ingest.add_argument("--license", default="")
    ingest.add_argument("--published-at")
    ingest.add_argument("--cache", type=Path)
    ingest.add_argument("--artifacts", type=Path)
    ingest.add_argument("--mailto", default="")
    ingest.add_argument("--no-full-text", action="store_true")
    ingest.add_argument("--no-retraction-check", action="store_true")
    ingest.add_argument("--allow-non-commercial", action="store_true")
    ingest.add_argument("--allow-unknown-license", action="store_true")
    ingest.add_argument("--enrich-known", action="store_true")
    ingest.add_argument("--profile", choices=PROFILE_NAMES, help="machine budget")
    ingest.add_argument("--json", action="store_true")

    ingest_pmc = add("ingest-pmc", _cmd_ingest_pmc)
    ingest_pmc.add_argument("--session", help="required unless --resume names a run")
    ingest_pmc.add_argument("--inventory", type=Path)
    ingest_pmc.add_argument("--prefix", default="")
    ingest_pmc.add_argument("--limit", type=int)
    ingest_pmc.add_argument("--run-id")
    ingest_pmc.add_argument("--resume", metavar="RUN_ID", help="continue a recorded run")
    ingest_pmc.add_argument("--queue", type=Path, help="bookmark file (default: <db>.bookmark.db)")
    ingest_pmc.add_argument("--chunk", type=int, default=100, help="versions planned per batch")
    ingest_pmc.add_argument("--dry-run", action="store_true", dest="dry_run")
    ingest_pmc.add_argument("--artifacts", type=Path)
    ingest_pmc.add_argument("--mailto", default="")
    ingest_pmc.add_argument("--allow-non-commercial", action="store_true")
    ingest_pmc.add_argument("--allow-unknown-license", action="store_true")
    ingest_pmc.add_argument("--workers", type=int, help="parallel fetches (profile default)")
    ingest_pmc.add_argument("--profile", choices=PROFILE_NAMES, help="machine budget")
    ingest_pmc.add_argument("--json", action="store_true")

    ingest_pdf = add("ingest-pdf", _cmd_ingest_pdf)
    ingest_pdf.add_argument("--session", required=True)
    ingest_pdf.add_argument("--file", required=True, type=Path)
    ingest_pdf.add_argument("--parser", required=True, choices=("grobid", "docling"))
    ingest_pdf.add_argument("--endpoint", required=True)
    ingest_pdf.add_argument("--title")
    ingest_pdf.add_argument("--author", action="append")
    ingest_pdf.add_argument("--year", type=int)
    ingest_pdf.add_argument("--license", required=True)
    ingest_pdf.add_argument("--topic")
    ingest_pdf.add_argument("--artifacts", type=Path)
    ingest_pdf.add_argument("--run-id")
    ingest_pdf.add_argument("--json", action="store_true")

    ingest_bibtex = add("ingest-bibtex", _cmd_ingest_bibtex)
    ingest_bibtex.add_argument("--session", required=True)
    ingest_bibtex.add_argument("--file", required=True, type=Path)
    ingest_bibtex.add_argument("--artifacts", type=Path)
    ingest_bibtex.add_argument("--pdf-dir", type=Path)
    ingest_bibtex.add_argument("--parser", choices=("grobid", "docling"), default="grobid")
    ingest_bibtex.add_argument("--endpoint", default="")
    ingest_bibtex.add_argument("--license", default="")
    ingest_bibtex.add_argument("--topic")
    ingest_bibtex.add_argument("--run-id")
    ingest_bibtex.add_argument("--json", action="store_true")

    pool_init = commands.add_parser("pool-init", help="create an empty pool catalogue")
    pool_init.add_argument("--pool", required=True, type=Path)
    pool_init.set_defaults(handler=_cmd_pool_init)

    pool_build = commands.add_parser("pool-build", help="fill the pool from snapshots")
    pool_build.add_argument("--pool", required=True, type=Path)
    pool_build.add_argument("--topics", type=Path, help="OpenAlex topic vocabulary (JSON)")
    pool_build.add_argument("--scimago", type=Path)
    pool_build.add_argument("--openalex", type=Path)
    pool_build.add_argument("--pmc-inventory", type=Path)
    pool_build.add_argument("--limit", type=int)
    pool_build.set_defaults(handler=_cmd_pool_build)

    pool_sync = commands.add_parser("pool-sync", help="update the catalogue incrementally")
    pool_sync.add_argument("--pool", required=True, type=Path)
    pool_sync.add_argument("--pmc-inventory", type=Path)
    pool_sync.add_argument("--openalex", type=Path)
    pool_sync.add_argument("--prune", action="store_true")
    pool_sync.add_argument("--limit", type=int)
    pool_sync.add_argument("--json", action="store_true")
    pool_sync.set_defaults(handler=_cmd_pool_sync)

    pool_query = commands.add_parser("pool-query", help="query the catalogue")
    pool_query.add_argument("--pool", required=True, type=Path)
    pool_query.add_argument("--domain")
    pool_query.add_argument("--field")
    pool_query.add_argument("--topic")
    pool_query.add_argument("--work-topic", dest="work_topic", help="alias of --topic")
    pool_query.add_argument("--quartile", action="append", choices=("Q1", "Q2", "Q3", "Q4"))
    pool_query.add_argument("--year-from", type=int, dest="year_from")
    pool_query.add_argument("--year-to", type=int, dest="year_to")
    pool_query.add_argument(
        "--has-full-text", action="store_const", const=True, default=None, dest="has_full_text"
    )
    pool_query.add_argument(
        "--license-open", action="store_const", const=True, default=None, dest="license_open"
    )
    pool_query.add_argument("--limit", type=int, default=50)
    pool_query.add_argument("--offset", type=int, default=0)
    pool_query.add_argument("--json", action="store_true")
    pool_query.set_defaults(handler=_cmd_pool_query)

    pool_get = commands.add_parser("pool-get", help="show one catalogue row")
    pool_get.add_argument("--pool", required=True, type=Path)
    pool_get.add_argument("--id", required=True)
    pool_get.set_defaults(handler=_cmd_pool_get)

    pool_stats = commands.add_parser("pool-stats", help="print catalogue counts")
    pool_stats.add_argument("--pool", required=True, type=Path)
    pool_stats.set_defaults(handler=_cmd_pool_stats)

    hydrate = commands.add_parser("hydrate", help="attach catalogue rows to the corpus")
    hydrate.add_argument("--pool", type=Path)
    hydrate.add_argument("--db", required=True, type=Path)
    hydrate.add_argument("--session")
    hydrate.add_argument("--topic", help="corpus research thread to bind the papers to")
    hydrate.add_argument("--work-topic", dest="work_topic", help="OpenAlex topic to select")
    hydrate.add_argument("--domain")
    hydrate.add_argument("--field")
    hydrate.add_argument("--quartile", action="append", choices=("Q1", "Q2", "Q3", "Q4"))
    hydrate.add_argument("--year-from", type=int, dest="year_from")
    hydrate.add_argument("--year-to", type=int, dest="year_to")
    hydrate.add_argument(
        "--has-full-text", action="store_const", const=True, default=None, dest="has_full_text"
    )
    hydrate.add_argument(
        "--license-open", action="store_const", const=True, default=None, dest="license_open"
    )
    hydrate.add_argument("--limit", type=int, default=50)
    hydrate.add_argument("--offset", type=int, default=0)
    hydrate.add_argument("--dry-run", action="store_true", dest="dry_run")
    hydrate.add_argument("--resume", metavar="RUN_ID", help="continue a recorded run")
    hydrate.add_argument("--run-id", dest="run_id", help="the id this run is recorded under")
    hydrate.add_argument("--chunk", type=int, default=50, help="candidates per recorded batch")
    hydrate.add_argument("--queue", type=Path, help="the bookmark file (default: <db>.bookmark.db)")
    hydrate.add_argument("--cache", type=Path)
    hydrate.add_argument("--artifacts", type=Path)
    hydrate.add_argument("--profile", choices=PROFILE_NAMES, help="machine budget")
    hydrate.add_argument("--mailto", default="")
    hydrate.add_argument("--allow-non-commercial", action="store_true", dest="allow_non_commercial")
    hydrate.add_argument(
        "--allow-unknown-license", action="store_true", dest="allow_unknown_license"
    )
    hydrate.add_argument("--no-full-text", action="store_true", dest="no_full_text")
    hydrate.add_argument("--no-retraction-check", action="store_true", dest="no_retraction_check")
    hydrate.add_argument("--json", action="store_true")
    hydrate.set_defaults(handler=_cmd_hydrate)

    fetch_supplements = add("fetch-supplements", _cmd_fetch_supplements)
    fetch_supplements.add_argument("--paper", help="only this paper's supplements")
    fetch_supplements.add_argument("--all", action="store_true", help="every pending supplement")
    fetch_supplements.add_argument("--limit", type=int, default=100)
    fetch_supplements.add_argument("--max-mb", type=float, dest="max_mb")
    fetch_supplements.add_argument(
        "--workers", type=int, help="parallel downloads (profile default)"
    )
    fetch_supplements.add_argument("--profile", choices=PROFILE_NAMES, help="machine budget")
    fetch_supplements.add_argument(
        "--kind", action="append", help="only these extensions, e.g. --kind xlsx"
    )
    fetch_supplements.add_argument(
        "--include-figures",
        action="store_true",
        dest="include_figures",
        help="also fetch figures and video",
    )
    fetch_supplements.add_argument("--cache", type=Path)
    fetch_supplements.add_argument("--artifacts", type=Path)
    fetch_supplements.add_argument("--mailto", default="")
    fetch_supplements.add_argument(
        "--allow-non-commercial", action="store_true", dest="allow_non_commercial"
    )
    fetch_supplements.add_argument(
        "--allow-unknown-license", action="store_true", dest="allow_unknown_license"
    )
    fetch_supplements.add_argument("--json", action="store_true")

    refresh = add("refresh", _cmd_refresh)
    refresh.add_argument("--session", required=True)
    refresh.add_argument("--cache", type=Path)
    refresh.add_argument("--artifacts", type=Path)
    refresh.add_argument("--mailto", default="")
    refresh.add_argument("--max-age-days", type=float, default=7.0)
    refresh.add_argument("--limit", type=int, default=100)
    refresh.add_argument("--json", action="store_true")

    cache_cmd = commands.add_parser("cache", help="inspect or purge the HTTP cache")
    cache_cmd.add_argument("--cache", type=Path)
    cache_cmd.add_argument("--db", type=Path)
    cache_cmd.add_argument("--purge-expired", action="store_true")
    cache_cmd.add_argument("--json", action="store_true")
    cache_cmd.set_defaults(handler=_cmd_cache)

    sources_cmd = commands.add_parser("sources", help="list ingest sources and policies")
    sources_cmd.add_argument("--json", action="store_true")
    sources_cmd.set_defaults(handler=_cmd_sources)

    pack_cmd = commands.add_parser("pack", help="export, import or verify a knowledge pack")
    pack_commands = pack_cmd.add_subparsers(dest="pack_command", required=True)

    pack_export = pack_commands.add_parser("export", help="write a pack from a corpus")
    pack_export.add_argument("--db", required=True, type=Path)
    pack_export.add_argument("--out", required=True, type=Path)
    pack_export.add_argument("--topic")
    pack_export.add_argument("--session")
    pack_export.add_argument(
        "--artifacts", type=Path, help="artifact store to read open texts from"
    )
    pack_export.set_defaults(handler=_cmd_pack_export)

    pack_verify = pack_commands.add_parser("verify", help="check a pack without importing it")
    pack_verify.add_argument("pack", type=Path)
    pack_verify.add_argument(
        "--artifacts", type=Path, help="artifact store with missing closed texts"
    )
    pack_verify.add_argument("--require-artifacts", action="store_true", dest="require_artifacts")
    pack_verify.set_defaults(handler=_cmd_pack_verify)

    pack_import = pack_commands.add_parser("import", help="import a pack in one transaction")
    pack_import.add_argument("--db", required=True, type=Path)
    pack_import.add_argument("pack", type=Path)
    pack_import.add_argument("--artifacts", type=Path, help="artifact store to verify closed texts")
    pack_import.add_argument("--no-verify-quotes", action="store_true", dest="no_verify_quotes")
    pack_import.set_defaults(handler=_cmd_pack_import)

    pack_build = pack_commands.add_parser("build", help="build a corpus pack from a local lake")
    pack_build.add_argument("--domain", required=True)
    pack_build.add_argument("--lake", required=True, type=Path)
    pack_build.add_argument("--query", required=True)
    pack_build.add_argument("--limit", required=True, type=int)
    pack_build.add_argument("--out", required=True, type=Path)
    pack_build.add_argument("--ontology", type=Path, help="offline ontology index for synonyms")
    pack_build.add_argument("--artifacts", type=Path, help="directory of <work_id>.txt open texts")
    pack_build.add_argument(
        "--license-allow",
        dest="license_allow",
        help="comma-separated open licenses (default: cc0,cc-by,cc-by-sa)",
    )
    pack_build.add_argument("--json", action="store_true")
    pack_build.set_defaults(handler=_cmd_pack_build)

    pack_fetch = pack_commands.add_parser("fetch", help="fetch a verified release pack")
    pack_fetch.add_argument("name")
    pack_fetch.add_argument("--out", type=Path, help="destination directory (default: cwd)")
    pack_fetch.add_argument(
        "--base-url",
        default=PACK_BASE_URL,
        help="release asset base URL (file:// is allowed for offline mirrors)",
    )
    pack_fetch.add_argument("--checksums", help="checksums URL (default: <base-url>/SHA256SUMS)")
    pack_fetch.add_argument("--sha256", help="hex digest to verify without SHA256SUMS")
    pack_fetch.set_defaults(handler=_cmd_pack_fetch)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse argv, run the selected command and return its exit code."""
    args = build_parser().parse_args(argv)
    handler: Callable[[argparse.Namespace], int] = args.handler
    return handler(args)
