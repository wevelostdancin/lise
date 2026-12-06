#!/usr/bin/env python3
"""The pass-7 gate for the domain-aware extraction prompt (v2).

Offline mode (default, no key, no network) proves the seam on the golden_8
corpus: the default call still produces the historical prompt bit for bit, every
domain pack produces its own deterministic prompt, and a claim that names an arm
is linked to the StudyContext that arm was written as — while an arm the answer
never defined is a rejected claim, not a silent null.

Live mode (`--live`, with LISE_LLM_API_KEY in the environment) is Contour B:
N = 5 independent passes over the eight golden papers with a fresh cache each
time, every raw answer written to its own receipt, and the counters reported as
median [min..max]. The receipts are the deterministic fixtures the offline gate
and external readers can replay without a key.

Usage:
  uv run python bench/platform/live_extract_v2.py --offline-verify
  LISE_LLM_API_KEY=... uv run python bench/platform/live_extract_v2.py --live \
      --model tencent/hy4-flash@provider=tencent/fp8 \
      --base-url https://polza.ai/api/v1 --reasoning-effort low
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from bench.corpora.loader import ensure_corpus  # noqa: E402
from lise.artifacts import FileArtifactStore  # noqa: E402
from lise.domains import DEFAULT_DOMAIN, get_domain_pack, list_domain_packs  # noqa: E402
from lise.extractor import (  # noqa: E402
    EXTRACTION_SYSTEM_PROMPT,
    MAX_PROMPT_CHARS,
    PROMPT_VERSION,
    SCHEMA_SHA256,
    ExtractionPrompt,
    RawExtraction,
    build_extraction_prompt,
    compile_extract_batch,
)
from lise.kernel import SqliteKernel  # noqa: E402
from lise.models import ValidationError  # noqa: E402
from lise_swarm.harvesting import (  # noqa: E402
    claims_from_response,
    compile_contexts_salvaging,
    normalized_facet_claims,
    refused_arm_claim_refs,
)

__all__ = ["main", "offline_verify", "replay_receipts"]

#: The domain-aware prompt digests the pass-7 receipts and CONTRACT pin. A pack
#: or template change must move these numbers deliberately, with a new gate.
_PINNED_V2_VERSIONS = {
    "biomed": "753736e4392a",
    "molecular_biology": "867a7ad5c841",
    "chemistry_materials": "237b5f2c4ee8",
    "general_science": "1d305f5b4dfb",
}

_FACETS = {
    "system": "the study system named in the text",
    "intervention": "the intervention named in the text",
    "outcome": "the outcome named in the text",
    "outcome_class": "other",
    "direction": "decrease",
    "study_type": "in_vivo",
    "dosage": "the dose named in the text",
}


def _papers(db: Path) -> list[str]:
    with SqliteKernel(db) as kernel:
        return sorted(entity.id for entity in kernel.corpus().page(kind="paper", limit=100))


def _synth_answer(prompt: ExtractionPrompt, *, arm: str | None, quote: str) -> dict[str, Any]:
    """One answer that exercises every new key of the v2 prompt."""
    claim: dict[str, Any] = {
        "text": "A synthetic finding for the prompt-shape gate",
        "quote": quote,
        "locator": "Results",
        "effect_metric": "1.8-fold over control",
        "facets": dict(_FACETS),
    }
    if arm is not None:
        claim["context"] = arm
    answer: dict[str, Any] = {"claims": [claim]}
    if arm is not None:
        answer["contexts"] = [
            {
                "name": arm,
                "system": _FACETS["system"],
                "study_type": _FACETS["study_type"],
                "intervention": _FACETS["intervention"],
                "comparator": "vehicle",
                "dosage_regime": "the dose named in the text",
                "locator": "Methods",
                "quote": quote,
            }
        ]
    return answer


def _first_line(prompt: ExtractionPrompt) -> str:
    for line in prompt.text.splitlines():
        if line.strip():
            return line.strip()
    raise SystemExit("the prompt has no quotable line")


def _compile_claims(
    prompt: ExtractionPrompt,
    answer: Mapping[str, Any],
    *,
    context_ids: Mapping[str, str] | None = None,
) -> Any:
    """Compile a synthetic answer as claims only, with the same salvage gate."""
    return compile_extract_batch(
        prompt,
        RawExtraction(raw_json=json.dumps({"claims": answer["claims"]}), model="offline"),
        session_id="offline-v2",
        context_ids=context_ids,
    )


def offline_verify(cache_dir: Path) -> dict[str, Any]:
    """Prove the prompt-version, domain and arm-linkage invariants without a model."""
    corpus = ensure_corpus("golden_8", cache_dir)
    db = corpus / "real2.db"
    if not db.is_file():
        raise SystemExit(f"golden_8 is missing its database: {db}")
    artifacts = FileArtifactStore(Path(f"{db}.artifacts"))
    paper_ids = _papers(db)
    if not paper_ids:
        raise SystemExit("golden_8 holds no papers")
    first = paper_ids[0]
    report: dict[str, Any] = {"papers": len(paper_ids), "domains": {}}
    with SqliteKernel(db) as kernel:

        def build(domain: str, *, include_contexts: bool, paper_id: str = first):
            return build_extraction_prompt(
                kernel,
                paper_id,
                artifact_store=artifacts,
                domain=domain,
                include_contexts=include_contexts,
            )

        default = build(DEFAULT_DOMAIN, include_contexts=False)
        if default.prompt_version != PROMPT_VERSION:
            raise SystemExit(
                f"the default prompt changed: {default.prompt_version} != {PROMPT_VERSION}"
            )
        if default.schema_sha256 != SCHEMA_SHA256:
            raise SystemExit(f"the default schema changed: {default.schema_sha256}")
        if default.messages[0]["content"] != EXTRACTION_SYSTEM_PROMPT:
            raise SystemExit("the default system message is no longer the historical one")

        seen_versions: dict[str, int] = {}
        for domain in list_domain_packs():
            prompt = build(domain, include_contexts=True)
            pack = get_domain_pack(domain)
            system = prompt.messages[0]["content"]
            for study_type in sorted(pack.study_types):
                if study_type not in system:
                    raise SystemExit(f"{domain}: study type {study_type!r} missing from the prompt")
            for outcome_class in sorted(pack.outcome_classes):
                if outcome_class not in system:
                    raise SystemExit(f"{domain}: outcome class {outcome_class!r} missing")
            if "dosage" not in system or "effect_metric" not in system:
                raise SystemExit(f"{domain}: the v2 prompt does not ask for dosage/effect_metric")
            if '"contexts"' not in system:
                raise SystemExit(f"{domain}: the v2 prompt does not ask for contexts")
            if prompt.prompt_version in seen_versions:
                raise SystemExit(f"{domain}: prompt version collides with another pack")
            seen_versions[prompt.prompt_version] = 1
            if prompt.prompt_version == PROMPT_VERSION:
                raise SystemExit(f"{domain}: the v2 prompt reused the default version")
            expected = _PINNED_V2_VERSIONS.get(domain)
            if expected is not None and prompt.prompt_version != expected:
                raise SystemExit(
                    f"{domain}: prompt version {prompt.prompt_version} is not the pinned"
                    f" {expected}; a pack or template edit needs a new gate and a receipt"
                )

            quote = _first_line(prompt)
            answer = _synth_answer(prompt, arm="arm_1", quote=quote)
            raw = RawExtraction(raw_json=json.dumps(answer), model="offline")
            contexts, refused, _refused_names = compile_contexts_salvaging(prompt, raw)
            if refused:
                raise SystemExit(f"{domain}: a valid arm was refused: {refused[0]}")
            batch = compile_extract_batch(
                prompt,
                RawExtraction(raw_json=json.dumps({"claims": answer["claims"]}), model="offline"),
                session_id="offline-v2",
                context_ids={contexts[0].name: "ctx-1"},
            )
            if len(batch.rejected):
                raise SystemExit(
                    f"{domain}: a valid arm claim was rejected: {batch.rejected[0].reason}"
                )
            claim = batch.claims[0]
            if claim["context_id"] != "ctx-1":
                raise SystemExit(f"{domain}: the claim did not link to its arm")
            if claim["effect_metric"] != "1.8-fold over control":
                raise SystemExit(f"{domain}: effect_metric was dropped")
            if claim["facets"].get("dosage") != _FACETS["dosage"]:
                raise SystemExit(f"{domain}: dosage facet was dropped")

            unknown = _synth_answer(prompt, arm="arm_missing", quote=quote)
            rejected = compile_extract_batch(
                prompt,
                RawExtraction(raw_json=json.dumps({"claims": unknown["claims"]}), model="offline"),
                session_id="offline-v2",
                context_ids={"arm_1": "ctx-1"},
            )
            if (
                len(rejected.rejected) != 1
                or "unknown context arm" not in rejected.rejected[0].reason
            ):
                raise SystemExit(f"{domain}: an unknown arm was not refused")

            report["domains"][domain] = {
                "prompt_version": prompt.prompt_version,
                "schema_sha256": prompt.schema_sha256,
                "study_types": len(pack.study_types),
                "outcome_classes": len(pack.outcome_classes),
                "chars": len(prompt.messages[0]["content"]),
            }

        # The gate must see the refusal modes the receipts actually contain;
        # never change the prompt to make a scenario pass.
        quote = _first_line(default)
        flat = _synth_answer(default, arm=None, quote=quote)
        flat_facets = flat["claims"][0].pop("facets")
        flat["claims"][0].update(flat_facets)
        flat_batch = _compile_claims(default, flat)
        if (
            len(flat_batch.claims) != 1
            or flat_batch.normalized_facets != 1
            or flat_batch.claims[0]["facets"].get("system") != _FACETS["system"]
        ):
            raise SystemExit("offline: a flat facet answer was not normalized once")

        paraphrase = _synth_answer(default, arm=None, quote=quote)
        paraphrase["claims"][0]["quote"] = "a paraphrase that is not in the paper"
        paraphrase_batch = _compile_claims(default, paraphrase)
        if (
            len(paraphrase_batch.rejected) != 1
            or "quote not found" not in paraphrase_batch.rejected[0].reason
        ):
            raise SystemExit("offline: a paraphrased quote was accepted")

        comparator = _synth_answer(default, arm=None, quote=quote)
        comparator["claims"][0]["facets"]["comparator"] = "vehicle"
        comparator_batch = _compile_claims(default, comparator)
        if (
            len(comparator_batch.rejected) != 1
            or "comparator" not in comparator_batch.rejected[0].reason
        ):
            raise SystemExit("offline: a comparator inside facets was accepted")

        too_long = _synth_answer(default, arm=None, quote=quote)
        too_long["claims"][0]["facets"]["system"] = "x" * 201
        long_batch = _compile_claims(default, too_long)
        if len(long_batch.rejected) != 1 or "200" not in long_batch.rejected[0].reason:
            raise SystemExit("offline: an over-long facet was accepted")

        v2_prompt = build(DEFAULT_DOMAIN, include_contexts=True)
        foreign = _synth_answer(v2_prompt, arm="arm_foreign", quote=_first_line(v2_prompt))
        foreign_batch = _compile_claims(v2_prompt, foreign, context_ids={"arm_1": "ctx-1"})
        if (
            len(foreign_batch.rejected) != 1
            or "unknown context arm" not in foreign_batch.rejected[0].reason
        ):
            raise SystemExit("offline: a foreign arm was accepted")
        report["refusal_modes"] = {
            "flat_normalized": flat_batch.normalized_facets,
            "paraphrase_rejected": len(paraphrase_batch.rejected),
            "comparator_rejected": len(comparator_batch.rejected),
            "long_facet_rejected": len(long_batch.rejected),
            "foreign_arm_rejected": len(foreign_batch.rejected),
        }
    report["ok"] = True
    return report


def _rejection_reasons(
    raw: RawExtraction, prompt: ExtractionPrompt, context_ids: Mapping[str, str]
) -> dict[str, int]:
    """Classify every claim the compiler actually refused.

    The buckets sum to ``claims_rejected``: a flat claim that normalization
    accepts is not a refusal, and a flat claim that later fails a quote or a
    length limit is counted under that real reason. Taking the reasons from the
    compiler (rather than reimplementing validation) keeps abbreviation
    expansion and the 200-character limit honest; the shape itself is reported
    separately as ``flat_shape_claims``.
    """
    data = json.loads(raw.raw_json)
    claims = data.get("claims") or ()
    reasons: dict[str, int] = {}
    batch = compile_extract_batch(
        prompt,
        RawExtraction(raw_json=json.dumps({"claims": claims}), model=raw.model),
        session_id="replay-reasons",
        context_ids=context_ids,
    )
    for rejected in batch.rejected:
        reason = rejected.reason
        if "comparator" in reason:
            key = "comparator"
        elif "context" in reason and "facet" in reason:
            key = "context-facet"
        elif "characters" in reason:
            key = "long"
        elif "quote not found" in reason:
            key = "quote"
        elif "unknown context arm" in reason:
            key = "arm"
        elif "effect_metric" in reason:
            key = "effect_metric"
        else:
            key = "other"
        reasons[key] = reasons.get(key, 0) + 1
    return reasons


def _compile_one(
    kernel: SqliteKernel,
    artifacts: FileArtifactStore,
    prompt: ExtractionPrompt,
    raw: RawExtraction,
) -> dict[str, Any]:
    try:
        contexts, refused_arms, refused_names = compile_contexts_salvaging(prompt, raw)
    except ValidationError as exc:
        return {
            "paper_id": prompt.paper_id,
            "error": str(exc),
            "claims": 0,
            "claims_rejected": 0,
            "arms_refused": 0,
            "rejected": 0,
            "rejected_reasons": {},
        }
    context_ids = {context.name: f"ctx-{index}" for index, context in enumerate(contexts)}
    claims, rejected, dropped, _reasons, normalized = claims_from_response(
        prompt,
        raw,
        evidence_tier="full_text",
        session_id="contour-b",
        context_ids=context_ids,
    )
    refs, ref_names = refused_arm_claim_refs(raw, refused_names)
    return {
        "paper_id": prompt.paper_id,
        "claims": len(claims),
        "claims_rejected": rejected,
        "arms_refused": len(refused_arms),
        "refused_arm_claim_refs": refs,
        "rejected": rejected + len(refused_arms),
        "refused_arms": list(refused_arms),
        "refused_arm_names": list(ref_names),
        "normalized_facets": normalized,
        "flat_shape_claims": normalized_facet_claims(raw),
        "dropped_response_keys": list(dropped),
        "rejected_reasons": _rejection_reasons(raw, prompt, context_ids),
        "contexts": len(contexts),
        "linked": sum(1 for claim in claims if claim.get("context_id")),
        "dosage": sum(1 for claim in claims if (claim.get("facets") or {}).get("dosage")),
        "effect_metric": sum(1 for claim in claims if claim.get("effect_metric")),
        "prompt_tokens": raw.prompt_tokens,
        "completion_tokens": raw.completion_tokens,
    }


def _one_run(
    *,
    run_index: int,
    db: Path,
    artifacts: FileArtifactStore,
    model: str,
    base_url: str,
    api_key: str,
    reasoning_effort: str,
    timeout: float,
    domain: str,
    concurrency: int,
) -> dict[str, Any]:
    from lise.llm import LlmConfig, OpenAiCompatibleClient

    config = LlmConfig(
        model=model,
        base_url=base_url,
        api_key=api_key,
        timeout=timeout,
        max_attempts=3,
        reasoning_effort=reasoning_effort,
    )
    # A fresh client per run and no cache: Contour B measures provider variance,
    # and a cache hit would turn five passes into one pass read five times.
    client = OpenAiCompatibleClient(config)
    receipts: list[dict[str, Any]] = []
    with SqliteKernel(db) as kernel:
        paper_ids = _papers(db)

        def call(paper_id: str) -> dict[str, Any]:
            prompt = build_extraction_prompt(
                kernel,
                paper_id,
                artifact_store=artifacts,
                max_chars=MAX_PROMPT_CHARS,
                domain=domain,
                include_contexts=True,
            )
            try:
                raw = client.complete(prompt)
            except Exception as exc:  # a provider failure is a measured outcome
                return {
                    "paper_id": paper_id,
                    "prompt_version": prompt.prompt_version,
                    "error": f"{type(exc).__name__}: {exc}",
                    "claims": 0,
                    "claims_rejected": 0,
                    "arms_refused": 0,
                    "refused_arm_claim_refs": 0,
                    "normalized_facets": 0,
                    "dropped_response_keys": [],
                    "rejected_reasons": {},
                    "rejected": 0,
                    "contexts": 0,
                    "linked": 0,
                    "dosage": 0,
                    "effect_metric": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                }
            row = _compile_one(kernel, artifacts, prompt, raw)
            row["prompt_version"] = prompt.prompt_version
            row["schema_sha256"] = prompt.schema_sha256
            row["artifact_sha256"] = prompt.artifact_sha256
            row["raw_json"] = raw.raw_json
            row["model"] = raw.model
            row["response_sha256"] = raw.response_sha256
            return row

        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            receipts = list(pool.map(call, paper_ids))

    reasons: dict[str, int] = {}
    for row in receipts:
        for reason, count in (row.get("rejected_reasons") or {}).items():
            reasons[reason] = reasons.get(reason, 0) + int(count)
    counters = {
        "papers": len(receipts),
        "failed": sum(1 for row in receipts if row.get("error")),
        "claims": sum(int(row.get("claims") or 0) for row in receipts),
        "claims_rejected": sum(int(row.get("claims_rejected") or 0) for row in receipts),
        "arms_refused": sum(int(row.get("arms_refused") or 0) for row in receipts),
        "refused_arm_claim_refs": sum(
            int(row.get("refused_arm_claim_refs") or 0) for row in receipts
        ),
        "normalized_facets": sum(int(row.get("normalized_facets") or 0) for row in receipts),
        "dropped_response_keys": sorted(
            {key for row in receipts for key in row.get("dropped_response_keys") or ()}
        ),
        "rejected_reasons": reasons,
        "rejected": sum(int(row.get("rejected") or 0) for row in receipts),
        "contexts": sum(int(row.get("contexts") or 0) for row in receipts),
        "linked": sum(int(row.get("linked") or 0) for row in receipts),
        "dosage": sum(int(row.get("dosage") or 0) for row in receipts),
        "effect_metric": sum(int(row.get("effect_metric") or 0) for row in receipts),
        "flat_shape_claims": sum(int(row.get("flat_shape_claims") or 0) for row in receipts),
        "prompt_tokens": sum(int(row.get("prompt_tokens") or 0) for row in receipts),
        "completion_tokens": sum(int(row.get("completion_tokens") or 0) for row in receipts),
    }
    return {
        "run": run_index,
        "model": model,
        "domain": domain,
        "counters": counters,
        "receipts": receipts,
    }


def _distribution(values: Sequence[float]) -> dict[str, float]:
    return {
        "median": statistics.median(values),
        "min": min(values),
        "max": max(values),
    }


def live_run(args: argparse.Namespace) -> int:
    key = os.environ.get(args.api_key_env, "")
    if not key:
        print(f"live: {args.api_key_env} is not set", file=sys.stderr)
        return 2
    corpus = ensure_corpus("golden_8", Path(args.cache_dir))
    db = corpus / "real2.db"
    artifacts = FileArtifactStore(Path(f"{db}.artifacts"))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    runs: list[dict[str, Any]] = []
    for index in range(1, args.runs + 1):
        result = _one_run(
            run_index=index,
            db=db,
            artifacts=artifacts,
            model=args.model,
            base_url=args.base_url,
            api_key=key,
            reasoning_effort=args.reasoning_effort,
            timeout=args.timeout,
            domain=args.domain,
            concurrency=args.concurrency,
        )
        receipt_path = out_dir / f"run-{index}.json"
        receipt_path.write_text(
            json.dumps(
                {
                    "format": "lise.extract-v2.receipt/1",
                    "run": index,
                    "model": args.model,
                    "base_url": args.base_url,
                    "domain": args.domain,
                    "prompt_version": result["receipts"][0]["prompt_version"]
                    if result["receipts"]
                    else "",
                    "corpus_id": "golden_8",
                    "counters": result["counters"],
                    "papers": result["receipts"],
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        runs.append(result)
        print(json.dumps({"run": index, "counters": result["counters"]}, sort_keys=True))

    metrics = (
        "claims",
        "claims_rejected",
        "arms_refused",
        "refused_arm_claim_refs",
        "normalized_facets",
        "rejected",
        "contexts",
        "linked",
        "dosage",
        "effect_metric",
        "flat_shape_claims",
        "rejected",
        "prompt_tokens",
        "completion_tokens",
        "failed",
    )
    reasons: dict[str, int] = {}
    for run in runs:
        for reason, count in run["counters"]["rejected_reasons"].items():
            reasons[reason] = reasons.get(reason, 0) + int(count)
    summary = {
        "format": "lise.extract-v2.summary/2",
        "corpus_id": "golden_8",
        "model": args.model,
        "domain": args.domain,
        "runs": args.runs,
        "n_papers": runs[0]["counters"]["papers"] if runs else 0,
        "metrics": {
            key: _distribution([float(run["counters"][key]) for run in runs]) for key in metrics
        },
        "rejected_reasons": reasons,
        "dropped_response_keys": sorted(
            {key for run in runs for key in run["counters"]["dropped_response_keys"]}
        ),
    }
    summary_path = out_dir / "summary.json"
    if summary_path.is_file():
        previous = json.loads(summary_path.read_text(encoding="utf-8"))
        if previous.get("format") == "lise.extract-v2.summary/1":
            (out_dir / "summary-v1.json").write_text(
                summary_path.read_text(encoding="utf-8"), encoding="utf-8"
            )
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary["metrics"], ensure_ascii=False, indent=2, sort_keys=True))
    empty = [run["run"] for run in runs if not run["counters"]["claims"]]
    if empty:
        print(f"live: runs with no compiled claim: {empty}", file=sys.stderr)
        return 1
    return 0


BASELINE_ACCEPTED = {1: 113, 2: 109, 3: 126, 4: 120, 5: 131}
BASELINE_REASONS = {
    "comparator": 16,
    "context-facet": 1,
    "long": 10,
    "quote": 10,
    "arm": 10,
}


def replay_receipts(cache_dir: Path, receipts_dir: Path | None = None) -> dict[str, Any]:
    """Recompile the five committed receipts offline, without a model call."""
    receipts_dir = (
        receipts_dir
        if receipts_dir is not None
        else ROOT / "bench/platform/receipts/2026-12-06-extract-v2"
    )
    corpus = ensure_corpus("golden_8", Path(cache_dir))
    db = corpus / "real2.db"
    if not db.is_file():
        raise SystemExit(f"golden_8 is missing its database: {db}")
    artifacts = FileArtifactStore(Path(f"{db}.artifacts"))
    runs: list[dict[str, Any]] = []
    total: dict[str, Any] = {
        "papers": 0,
        "failed": 0,
        "claims": 0,
        "claims_rejected": 0,
        "arms_refused": 0,
        "refused_arm_claim_refs": 0,
        "normalized_facets": 0,
        "flat_shape_claims": 0,
        "rejected": 0,
        "contexts": 0,
        "linked": 0,
        "dosage": 0,
        "effect_metric": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
    }
    total_reasons: dict[str, int] = {}
    total_dropped: set[str] = set()
    with SqliteKernel(db) as kernel:
        by_digest = {
            str(entity.payload["artifact_sha256"]): entity.id
            for entity in kernel.corpus().page(kind="paper", limit=100)
        }
        # The receipts were written before a paper-id normalization change;
        # the artifact digest is the stable identity of what the model saw.
        prompts: dict[str, ExtractionPrompt] = {}
        for index in range(1, 6):
            path = Path(receipts_dir) / f"run-{index}.json"
            receipt = json.loads(path.read_text(encoding="utf-8"))
            counters: dict[str, Any] = {key: 0 for key in total}
            dropped: set[str] = set()
            reasons: dict[str, int] = {}
            for paper in receipt["papers"]:
                counters["papers"] += 1
                paper_id = by_digest.get(str(paper.get("artifact_sha256") or ""))
                if paper_id is None:
                    counters["failed"] += 1
                    continue
                prompt = prompts.get(paper_id)
                if prompt is None:
                    prompt = build_extraction_prompt(
                        kernel,
                        paper_id,
                        artifact_store=artifacts,
                        max_chars=MAX_PROMPT_CHARS,
                        domain=receipt["domain"],
                        include_contexts=True,
                    )
                    prompts[paper_id] = prompt
                if (
                    prompt.prompt_version != paper.get("prompt_version")
                    or prompt.schema_sha256 != paper.get("schema_sha256")
                    or prompt.artifact_sha256 != paper.get("artifact_sha256")
                ):
                    counters["failed"] += 1
                    continue
                raw = RawExtraction(raw_json=paper["raw_json"], model=paper.get("model", "replay"))
                row = _compile_one(kernel, artifacts, prompt, raw)
                if row.get("error"):
                    counters["failed"] += 1
                    continue
                for key in counters:
                    counters[key] += int(row.get(key) or 0)
                dropped.update(row.get("dropped_response_keys") or ())
                for reason, count in (row.get("rejected_reasons") or {}).items():
                    reasons[reason] = reasons.get(reason, 0) + int(count)
            counters["dropped_response_keys"] = sorted(dropped)
            counters["rejected_reasons"] = reasons
            runs.append({"run": index, "counters": counters})
    for run in runs:
        for key in total:
            total[key] += int(run["counters"][key])
        total_dropped.update(run["counters"]["dropped_response_keys"])
        for reason, count in run["counters"]["rejected_reasons"].items():
            total_reasons[reason] = total_reasons.get(reason, 0) + int(count)
    total["dropped_response_keys"] = sorted(total_dropped)
    total["rejected_reasons"] = total_reasons
    return {
        "format": "lise.extract-v2.replay/1",
        "corpus_id": "golden_8",
        "runs": runs,
        "counters": total,
        "rejected_reasons": total_reasons,
    }


def baseline_errors(report: Mapping[str, Any]) -> list[str]:
    """The pass-11a replay gate: accepted per run and the v1 reason split."""
    accepted = {int(run["run"]): int(run["counters"]["claims"]) for run in report["runs"]}
    counters = report["counters"]
    errors: list[str] = []
    if accepted != BASELINE_ACCEPTED:
        errors.append(f"accepted {accepted} != {BASELINE_ACCEPTED}")
    if int(counters["claims"]) != 599:
        errors.append(f"claims {counters['claims']} != 599")
    if int(counters["claims_rejected"]) != 47:
        errors.append(f"claims_rejected {counters['claims_rejected']} != 47")
    if int(counters["arms_refused"]) != 5:
        errors.append(f"arms_refused {counters['arms_refused']} != 5")
    if int(counters["refused_arm_claim_refs"]) != 10:
        errors.append(f"refused_arm_claim_refs {counters['refused_arm_claim_refs']} != 10")
    if int(counters["normalized_facets"]) != 154:
        errors.append(f"normalized_facets {counters['normalized_facets']} != 154")
    if int(counters["flat_shape_claims"]) != 167:
        errors.append(f"flat_shape_claims {counters['flat_shape_claims']} != 167")
    if dict(report["rejected_reasons"]) != BASELINE_REASONS:
        errors.append(f"reasons {dict(report['rejected_reasons'])} != {BASELINE_REASONS}")
    if int(counters["failed"]):
        errors.append(f"failed {counters['failed']} != 0")
    return errors


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Domain-aware prompt v2 gate (pass 7)")
    parser.add_argument("--offline-verify", action="store_true", help="run the offline gate only")
    parser.add_argument("--live", action="store_true", help="run Contour B (needs an API key)")
    parser.add_argument(
        "--replay-receipts",
        action="store_true",
        help="recompile committed receipts offline and report counters",
    )
    parser.add_argument(
        "--assert-baseline",
        action="store_true",
        help="with --replay-receipts, fail if the pass-11a numbers moved",
    )
    parser.add_argument(
        "--receipts-dir",
        default=str(ROOT / "bench/platform/receipts/2026-12-06-extract-v2"),
    )
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--model", default="tencent/hy4-flash@provider=tencent/fp8")
    parser.add_argument("--base-url", default="https://polza.ai/api/v1")
    parser.add_argument("--api-key-env", default="LISE_LLM_API_KEY")
    parser.add_argument("--reasoning-effort", default="low")
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--domain", default=DEFAULT_DOMAIN)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--cache-dir", default=str(ROOT / ".bench-cache"))
    parser.add_argument(
        "--out-dir",
        default=str(ROOT / "bench/platform/receipts/2026-12-06-extract-v2"),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.live:
        return live_run(args)
    if args.replay_receipts or args.assert_baseline:
        report = replay_receipts(Path(args.cache_dir), Path(args.receipts_dir))
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        errors = baseline_errors(report) if args.assert_baseline else []
        for error in errors:
            print(f"replay baseline: {error}", file=sys.stderr)
        return 1 if errors else 0
    report = offline_verify(Path(args.cache_dir))
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
