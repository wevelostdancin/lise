"""Live pilot on the human_sr_v1 ground truth: do lise's agents reach the
human review's result?

The ground truth is the review table of a CC BY meta-analysis (PMC4861343,
PLOS ONE 2016) of ketogenic diets in mouse tumour models: an overall
tumour-growth-delaying effect, with a weaker effect in brain-tumour /
late-start subgroup. This script builds a real corpus from the seven CC BY
primary texts, runs the real ResearchSwarm with a live model, and reports:

- coverage: how many of the human studies with a redistributable text became
  papers with verified claims;
- extraction: claims and StudyContexts per paper, with rejection counters;
- conflicts: the run's own scoped disagreement pairs;
- directional agreement: does the corpus claim the KD delays tumour growth
  (the review's overall conclusion), and does it surface the brain subgroup
  attenuation (MR 0.89, HPDI [0.76, 1.04]) rather than hiding it.

The script never prints the API key and writes its report under data/pilot/.
It is a pilot harness, not a test: it needs a live model and network.

Usage:
    .venv/bin/python -m bench.pilot.human_sr_live \
        --base-url https://polza.ai/api/v1 \
        --model deepseek/deepseek-v4.1-flash-1017@provider=alibaba
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any

from bench.corpora.loader import ensure_corpus
from lise.artifacts import FileArtifactStore
from lise.ingest.jats import parse_jats
from lise.kernel import SqliteKernel
from lise.llm import LlmCache, LlmConfig, OpenAiCompatibleClient
from lise.models import Paper
from lise.resolve import corpus_conflicts
from lise.service import attach_paper
from lise_swarm.engine import ResearchSwarm
from lise_swarm.models import ResearchQuery

__all__ = ["main", "run_pilot"]

ROOT = Path(__file__).resolve().parents[2]
TRUTH_PATH = ROOT / "bench" / "corpora" / "human_sr" / "human_ground_truth.json"
DATA = ROOT / "data" / "pilot"
QUESTION = (
    "Does a ketogenic diet delay tumour growth and prolong survival in mouse "
    "cancer models, compared with a standard high-carbohydrate diet?"
)


def _credential(name: str) -> str:
    """Resolve a provider key without ever printing it."""
    value = os.environ.get("LISE_LLM_API_KEY", "") or os.environ.get(name, "")
    if value:
        return value
    path = Path.home() / ".dsh" / ".credentials.yaml"
    if not path.is_file():
        return ""
    section = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        head = re.match(r"^([A-Za-z0-9_.-]+):", line)
        if head:
            section = head.group(1)
            continue
        match = re.match(r"^\s+([A-Z0-9_]+):\s*(\S.*)$", line)
        if section == "refs" and match and match.group(1) == name:
            return match.group(2).strip().strip('"').strip("'")
    return ""


def _year(published: str) -> int:
    head = str(published or "")[:4]
    return int(head) if head.isdigit() else 0


def run_pilot(
    *,
    base_url: str,
    model: str,
    api_key: str,
    max_fulltexts: int,
    timeout: float,
    cache_path: Path,
) -> dict[str, Any]:
    corpus_dir = ensure_corpus("human_sr_v1")
    truth = json.loads(TRUTH_PATH.read_text(encoding="utf-8"))
    rows = truth.get("rows") or []
    text_rows = {
        str(row["pmcid"]): row for row in rows if row.get("text_available") and row.get("pmcid")
    }
    # The review itself carries the answer; a blind test must not read it.
    review_pmcid = str(truth["review"]["pmcid"])

    work = DATA / "human_sr"
    work.mkdir(parents=True, exist_ok=True)
    db_path = work / "corpus.db"
    for leftover in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
        leftover.unlink(missing_ok=True)
    artifacts = FileArtifactStore(work / "artifacts")
    cache = LlmCache(cache_path)
    client = OpenAiCompatibleClient(
        LlmConfig(model=model, base_url=base_url, api_key=api_key, timeout=timeout, max_attempts=3),
        cache=cache,
    )
    paper_ids: list[str] = []
    paper_by_pmcid: dict[str, str] = {}
    with SqliteKernel(db_path) as kernel:
        for text_file in sorted((corpus_dir / "texts").iterdir()):
            if not text_file.is_file() or text_file.name.startswith(review_pmcid):
                continue
            parsed = parse_jats(text_file.read_bytes())
            meta = parsed.metadata
            pmcid = meta.pmcid or text_file.stem.split(".")[0]
            year = _year(meta.published_at)
            paper_id = attach_paper(
                kernel,
                Paper(
                    title=meta.title or pmcid,
                    authors=meta.authors or ("Unknown",),
                    year=year or None,
                    pmcid=pmcid,
                    doi=meta.doi or None,
                    published_at=f"{year:04d}-01-01" if year else "",
                    abstract=parsed.text[:1_500],
                    allowed_use="open",
                    license="cc-by",
                ),
                session_id="pilot-human-sr",
                artifact_store=artifacts,
                artifact_text=parsed.text,
            )
            paper_ids.append(paper_id)
            paper_by_pmcid[pmcid] = paper_id

        swarm = ResearchSwarm(
            kernel,
            artifacts,
            extractor=client,
            session_id="pilot-human-sr",
        )
        query = ResearchQuery(
            QUESTION,
            max_abstracts=0,
            max_fulltexts=max_fulltexts,
            token_budget=500_000,
        )
        result = asyncio.run(swarm.run(query, paper_ids=paper_ids))

        claims = [
            claim
            for paper_id in paper_ids
            for claim in kernel.corpus().claims_of(paper_id, limit=500)
        ]
        contexts = kernel.corpus().page(kind="context", limit=500)
        delta = corpus_conflicts(kernel, domain="biomed")
        pool = set(paper_ids)
        pairs = [
            pair
            for pair in delta.get("pairs") or ()
            if all(str(pid) in pool for pid in pair.get("papers") or ())
        ]
        covered = {
            pmcid: len(kernel.corpus().claims_of(paper_id, limit=500))
            for pmcid, paper_id in paper_by_pmcid.items()
        }

    cache.close()

    def direction_of(claim: Any) -> str:
        return str((claim.payload.get("facets") or {}).get("direction") or "")

    tumor = [
        claim
        for claim in claims
        if (claim.payload.get("facets") or {}).get("outcome_class") == "tumor_burden"
    ]
    directions: dict[str, int] = {}
    for claim in tumor:
        directions[direction_of(claim)] = directions.get(direction_of(claim), 0) + 1
    survival = [
        claim
        for claim in claims
        if re.search(
            r"surviv|death|mortality|mean survival", str(claim.payload.get("text", "")), re.I
        )
    ]
    brain = [
        claim
        for claim in claims
        if re.search(
            r"brain|glioma|intracranial",
            " ".join(str(v) for v in (claim.payload.get("facets") or {}).values()),
            re.I,
        )
    ]
    report = {
        "format": "lise.pilot.human-sr/1",
        "question": QUESTION,
        "model": model,
        "human_review": {
            "pmcid": truth["review"]["pmcid"],
            "doi": truth["review"]["doi"],
            "title": truth["review"]["title"],
            "conclusion": (
                "Overall tumour-growth-delaying effect of unrestricted KDs in mice; "
                "the brain-tumour/late-start subgroup was less effective "
                "(MR = 0.89, HPDI [0.76, 1.04])."
            ),
        },
        "run_id": result.run_id,
        "manifest_sha256": result.manifest_sha256,
        "papers": len(paper_ids),
        "claims": len(claims),
        "tumor_claims": len(tumor),
        "tumor_directions": directions,
        "survival_claims": len(survival),
        "brain_claims": len(brain),
        "contexts": len(contexts),
        "conflict_pairs": len(pairs),
        "conflict_verdicts": {str(pair.get("verdict")): str(pair.get("verdict")) for pair in pairs},
        "covered_human_studies": covered,
        "coverage": {
            "human_rows_with_text": len(text_rows),
            "covered": sum(1 for count in covered.values() if count > 0),
        },
        "spend": result.spend_summary.as_dict(),
        "rejected": result.spend_summary.rejected_claims,
    }
    dominant = max(directions, key=directions.get) if directions else ""
    report["assessment"] = {
        "dominant_tumour_direction": dominant,
        # The review's overall finding is a tumour-growth-delaying effect: a
        # claim that the ketogenic diet decreased tumour burden agrees with it.
        "agrees_with_human_overall": dominant == "decrease",
        "brain_claims": len(brain),
        "brain_directions": {
            direction: sum(1 for claim in brain if direction_of(claim) == direction)
            for direction in {direction_of(claim) for claim in brain}
        },
        "conflicts_found": len(pairs),
    }
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "human_sr_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="live pilot on human_sr_v1")
    parser.add_argument("--model", default="deepseek/deepseek-v4.1-flash-1017@provider=alibaba")
    parser.add_argument("--base-url", default="https://polza.ai/api/v1", dest="base_url")
    parser.add_argument("--api-key-env", default="POLZA_API_KEY", dest="api_key_env")
    parser.add_argument("--max-fulltexts", type=int, default=7, dest="max_fulltexts")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--cache", type=Path, default=DATA / "llm-cache.db")
    args = parser.parse_args(argv)
    key = _credential(args.api_key_env)
    if not key:
        print(f"pilot: no live model key in {args.api_key_env} or LISE_LLM_API_KEY", flush=True)
        return 2
    report = run_pilot(
        base_url=args.base_url,
        model=args.model,
        api_key=key,
        max_fulltexts=max(1, args.max_fulltexts),
        timeout=args.timeout,
        cache_path=args.cache,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
