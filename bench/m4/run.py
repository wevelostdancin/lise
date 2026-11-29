#!/usr/bin/env python3
"""Kill-experiment for M4: is a claim-level novelty judge stable?

For one claim the script retrieves its earlier condition cluster (same arm and
outcome entity, earlier paper, other paper), writes three prompt variants --
candidate order, reversed order, and swapped wording -- lets a harness subagent
answer each, and reports how often the three answers agree. Nothing is written to
the corpus.

Usage:
  python bench/m4/run.py --db DB --dir DIR build --claim ID [--claim ID ...]
  python bench/m4/run.py --db DB --dir DIR apply --json OUT
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from lise.kernel import SqliteKernel
from lise.models import ValidationError, normalize_entity_name
from lise.resolve import split_condition

MODEL = "hy4-flash (harness subagent, reasoning max)"
STATUSES = ("known", "contested", "novel")
SYSTEM = (
    "You judge whether a research finding is new. You get one claim and a numbered "
    "list of earlier claims from the same condition cluster: same intervention and "
    "outcome, published before the claim's paper. Return exactly one JSON object "
    'shaped like {"status": "known", "prior": [0], "justification": "one sentence"}. '
    "status is known when at least one earlier claim reports the same finding (the "
    "same direction of effect in a comparable model), contested when an earlier "
    "claim reports the same finding with the opposite direction or the earlier "
    "claims disagree with each other, and novel when no earlier claim reports it. "
    "prior lists the indices of the earlier claims that carry the answer; it may be "
    "empty only for novel. Never invent an index or a claim. Answer with JSON only."
)
SWAPPED = (
    "You judge whether a research finding is new. You get one claim and a numbered "
    "list of earlier claims from the same condition cluster: same intervention and "
    "outcome, published before the claim's paper. Which earlier claims, if any, "
    "already report this finding? Return exactly one JSON object shaped like "
    '{"status": "known", "prior": [0], "justification": "one sentence"}. status is '
    "known when an earlier claim reports the same finding, contested when an earlier "
    "claim reports it with the opposite direction or the earlier claims disagree, "
    "and novel when none reports it. prior lists the indices that carry the answer "
    "and is empty only for novel. Never invent an index or a claim. Answer with JSON "
    "only."
)


def _entity_names(corpus: Any) -> list[tuple[str, str]]:
    names = [
        (normalize_entity_name(name), node_id) for _, name, node_id in corpus.all_entity_names()
    ]
    names.sort(key=lambda item: -len(item[0]))
    return names


def _entity_in(names: list[tuple[str, str]], value: str) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    text = normalize_entity_name(raw)
    hits = {
        node
        for name, node in names
        if re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", text)
    }
    return next(iter(hits)) if len(hits) == 1 else None


def _cluster_key(corpus: Any, names: list[tuple[str, str]], claim: Any) -> tuple[str, str] | None:
    facets = claim.payload.get("facets") or {}
    arm, _ = split_condition(str(facets.get("intervention") or ""))
    arm_node = _entity_in(names, arm)
    outcome_node = _entity_in(names, str(facets.get("outcome") or ""))
    return (arm_node, outcome_node) if arm_node and outcome_node else None


def _papers(kernel: SqliteKernel) -> dict[str, dict[str, Any]]:
    return {str(node.id): node.payload for node in kernel.corpus().page(kind="paper", limit=10_000)}


def _prompt(claim_text: str, priors: list[dict[str, Any]], *, swapped: bool) -> str:
    lines = [SYSTEM if not swapped else SWAPPED, "", f"Claim: {claim_text}", "", "Earlier claims:"]
    for index, prior in enumerate(priors):
        lines.append(f"[{index}] ({prior['published_at']}) {prior['text']}")
        lines.append(f"    quote: {prior['quote'][:300]}")
    lines.append("")
    lines.append("Answer with the JSON object only.")
    return "\n".join(lines)


def build(db: Path, out: Path, claim_ids: list[str]) -> int:
    out.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = []
    with SqliteKernel(db) as kernel:
        corpus = kernel.corpus()
        names = _entity_names(corpus)
        papers = _papers(kernel)
        claims = [(str(node.id), node) for node in corpus.page(kind="claim", limit=100_000)]
        keys = {claim_id: _cluster_key(corpus, names, claim) for claim_id, claim in claims}
        for claim_id in claim_ids:
            claim = corpus.get(claim_id)
            if claim is None or claim.kind != "claim":
                raise SystemExit(f"unknown claim {claim_id}")
            key = keys.get(claim_id)
            if key is None:
                raise SystemExit(f"claim {claim_id} is not in a condition cluster")
            paper = papers.get(str(claim.payload.get("paper_id") or ""), {})
            day = str(paper.get("published_at") or "")
            priors = []
            for other_id, other in claims:
                if other_id == claim_id:
                    continue
                if keys.get(other_id) != key:
                    continue
                other_paper = papers.get(str(other.payload.get("paper_id") or ""), {})
                other_day = str(other_paper.get("published_at") or "")
                if str(other.payload.get("paper_id")) == str(claim.payload.get("paper_id")):
                    continue
                if not other_day or not day or other_day >= day:
                    continue
                priors.append(
                    {
                        "claim_id": other_id,
                        "citation_token": str(other.payload.get("citation_token") or ""),
                        "text": str(other.payload.get("text") or ""),
                        "quote": str(other.payload.get("quote") or ""),
                        "published_at": other_day,
                    }
                )
            priors.sort(key=lambda item: item["published_at"])
            variants = [
                ("order", priors),
                ("reversed", list(reversed(priors))),
                ("swapped", priors),
            ]
            files = []
            for name, shown in variants:
                filename = f"{claim_id}.{name}.prompt.md"
                (out / filename).write_text(
                    _prompt(str(claim.payload.get("text") or ""), shown, swapped=name == "swapped"),
                    encoding="utf-8",
                )
                files.append({"variant": name, "file": filename, "priors": shown})
            manifest.append(
                {
                    "claim_id": claim_id,
                    "claim": str(claim.payload.get("text") or ""),
                    "published_at": day,
                    "variants": files,
                }
            )
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(
        json.dumps({"claims": len(manifest), "variants": sum(len(m["variants"]) for m in manifest)})
    )
    return 0


def _parse(answer: str, priors: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        data = json.loads(answer)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"answer is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError("answer must be an object")
    status = data.get("status")
    if status not in STATUSES:
        raise ValidationError(f"unknown status {status!r}")
    chosen = data.get("prior", [])
    if not isinstance(chosen, list):
        raise ValidationError("prior must be a list")
    ids = []
    for index in chosen:
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(priors):
            raise ValidationError(f"prior index {index!r} is outside the {len(priors)} shown")
        ids.append(priors[index]["claim_id"])
    justification = data.get("justification")
    if not isinstance(justification, str) or not justification.strip():
        raise ValidationError("a verdict needs a justification")
    if status == "novel" and ids:
        raise ValidationError("a novel verdict cannot name prior claims")
    return {"status": status, "prior": ids, "justification": justification.strip()}


def apply(out: Path, report_path: Path | None) -> int:
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    reports = []
    for item in manifest:
        verdicts = []
        for variant in item["variants"]:
            answer = (out / f"{item['claim_id']}.{variant['variant']}.answer.json").read_text(
                encoding="utf-8"
            )
            parsed = _parse(answer, variant["priors"])
            verdicts.append({"variant": variant["variant"], **parsed})
        counts = Counter(verdict["status"] for verdict in verdicts)
        status, top = counts.most_common(1)[0]
        reports.append(
            {
                "claim_id": item["claim_id"],
                "claim": item["claim"],
                "published_at": item["published_at"],
                "priors": len(item["variants"][0]["priors"]),
                "status": status,
                "stability": round(top / len(verdicts), 3),
                "verdicts": verdicts,
            }
        )
    payload = {
        "claims": len(reports),
        "mean_stability": round(sum(r["stability"] for r in reports) / len(reports), 3)
        if reports
        else 0.0,
        "reports": reports,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    if report_path is not None:
        report_path.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--claim", action="append", default=None)
    parser.add_argument("--json", type=Path)
    parser.add_argument("action", choices=("build", "apply"))
    args = parser.parse_args(argv)
    if args.action == "build":
        return build(args.db, args.dir, args.claim or [])
    return apply(args.dir, args.json)


if __name__ == "__main__":
    sys.exit(main())
