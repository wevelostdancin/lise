#!/usr/bin/env python3
"""What would a finer novelty cluster key do to the false-novel count?

The current key is (arm entity, outcome class). Two proposed refinements add a
co-intervention signature and an endpoint signature. This script re-scores the
already-recorded novelty verdicts under each key without calling a model: the
verdicts stay as the model gave them, only the set of earlier claims changes.

It answers one question: how much of the false-novel share is the key being
coarser than the claim, and how much survives a finer key. It is an analysis,
not a product change; a finer key is proposed in docs/plans/2026-11-29-novelty-
key-v2.md.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from lise.kernel import SqliteKernel
from lise.models import normalize_entity_name
from lise.novelty import cluster_key
from lise.resolve import split_condition

_SAME_DIRECTION = frozenset({"increase", "decrease", "no_effect"})
_CONNECTORS = frozenset(
    {
        "plus",
        "and",
        "with",
        "vs",
        "versus",
        "compared",
        "to",
        "supplemented",
        "enriched",
        "combined",
        "alone",
        "the",
        "of",
        "in",
        "on",
    }
)
_ENDPOINT_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("metastasis", ("metasta", "nodule", "lung/body weight", "lung-to-body weight")),
    ("bioluminescence", ("bioluminescence",)),
    ("weight", ("tumor weight", "tumour weight", "organ weight")),
    ("volume", ("tumor volume", "tumour volume", "tumor size", "tumour size")),
    ("growth", ("tumor growth", "tumour growth", "tumor burden", "tumour burden")),
)


def _entity_names(corpus: Any) -> list[tuple[str, str]]:
    names = [
        (normalize_entity_name(name), node_id) for _, name, node_id in corpus.all_entity_names()
    ]
    names.sort(key=lambda item: -len(item[0]))
    return names


def _co_intervention(intervention: str, names: list[tuple[str, str]]) -> tuple[str, ...]:
    """Tokens left in the arm after the arm entity's names are removed."""
    arm, _ = split_condition(intervention)
    text = normalize_entity_name(arm)
    for name, _ in names:
        if name:
            text = re.sub(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", " ", text)
    tokens = re.findall(r"[a-z0-9β-]+", text)
    return tuple(sorted({token for token in tokens if token not in _CONNECTORS and len(token) > 2}))


def _endpoint(facets: dict[str, str]) -> str:
    outcome_class = str(facets.get("outcome_class") or "").strip()
    if outcome_class != "tumor_burden":
        return outcome_class or "none"
    text = str(facets.get("outcome") or "").casefold()
    for label, needles in _ENDPOINT_RULES:
        if any(needle in text for needle in needles):
            return label
    return "other"


def _key(
    variant: str,
    base: tuple[str, ...] | None,
    facets: dict[str, str],
    names: list[tuple[str, str]],
) -> tuple[str, ...] | None:
    if base is None:
        return None
    arm = base[0]
    if variant == "current":
        return base
    if variant == "co":
        return (
            arm,
            "co:" + "+".join(_co_intervention(str(facets.get("intervention") or ""), names)),
            base[1],
        )
    if variant == "endpoint":
        return (arm, base[1], "endpoint:" + _endpoint(facets))
    if variant == "both":
        return (
            arm,
            "co:" + "+".join(_co_intervention(str(facets.get("intervention") or ""), names)),
            base[1],
            "endpoint:" + _endpoint(facets),
        )
    raise SystemExit(f"unknown variant {variant}")


def _has_earlier_prior(
    key: tuple[str, ...] | None,
    key_of: dict[str, tuple[str, ...] | None],
    paper_of: dict[str, str],
    day_of: dict[str, str],
    claim_id: str,
) -> bool:
    if key is None:
        return False
    own_paper = paper_of[claim_id]
    own_day = day_of.get(own_paper, "")
    if not own_day:
        return False
    return any(
        other != claim_id
        and paper_of[other] != own_paper
        and key_of[other] == key
        and day_of.get(paper_of[other], "")
        and day_of[paper_of[other]] < own_day
        for other in key_of
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True, help="cross_model JSON")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    report = json.loads(args.report.read_text(encoding="utf-8"))
    verdicts = {row["claim_id"]: row for row in report["rows"]}
    with SqliteKernel(args.db) as store:
        corpus = store.corpus()
        claims = list(corpus.page(kind="claim", limit=100000))
        papers = {p.id: p.payload for p in corpus.page(kind="paper", limit=1000)}
        names = _entity_names(corpus)
        facets = {c.id: dict(c.payload.get("facets") or {}) for c in claims}
        base_keys = {c.id: cluster_key(store, c.id) for c in claims}
    paper_of = {c.id: str(c.payload.get("paper_id") or "") for c in claims}
    day_of = {pid: str(p.get("published_at") or "")[:10] for pid, p in papers.items()}

    rows: list[dict[str, Any]] = []
    for variant in ("current", "co", "endpoint", "both"):
        key_of = {cid: _key(variant, base_keys[cid], facets[cid], names) for cid in facets}
        novel = [
            cid for cid, row in verdicts.items() if row.get("combined", {}).get("status") == "novel"
        ]
        false_novel = [
            cid
            for cid in novel
            if verdicts[cid].get("claim_direction") in _SAME_DIRECTION
            and _has_earlier_prior(key_of[cid], key_of, paper_of, day_of, cid)
        ]
        with_prior = [
            cid
            for cid in verdicts
            if _has_earlier_prior(key_of[cid], key_of, paper_of, day_of, cid)
        ]
        groups: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for cid, key in key_of.items():
            if key is not None:
                groups[key].add(paper_of[cid])
        rows.append(
            {
                "variant": variant,
                "keys": len(groups),
                "keys_crossing_papers": sum(1 for pids in groups.values() if len(pids) > 1),
                "judged_claims_with_prior": len(with_prior),
                "novel_verdicts": len(novel),
                "false_novel": len(false_novel),
                "false_novel_ids": false_novel,
            }
        )
    payload = {"db": str(args.db), "report": str(args.report), "variants": rows}
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    if args.json is not None:
        args.json.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
