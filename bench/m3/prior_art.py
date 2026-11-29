#!/usr/bin/env python3
"""Measure the temporal prior-art substrate: is M4 measurable on this corpus?

M4 asks for a temporal novelty auditor: search the corpus for a claim's prior
art before a cutoff, judge whether the finding is already known, and report a
stability rate and a false-novel rate. All three numbers need prior art that
spans two papers published on different days. This script counts exactly that
substrate, deterministically and without a model:

  exact    same (system, intervention, outcome, direction) as text
  finding  same (system, intervention, outcome)
  pair     same (intervention, outcome), any system -- the loosest rule a
           novelty judge could use without reading the claim
  canonical  the same pair after resolving values to corpus entities
           (name index + the claim's mentions), so "KD" and "ketogenic diet"
           are one key

A tier key counts only when it is owned by two papers with different
`published_at`. Zero such keys means a blind judge sees empty prior art, says
"novel" every time, and the stability / false-novel numbers measure nothing.

Usage:
  python bench/m3/prior_art.py --db /tmp/lise-real/relevance.db [--json PATH]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from lise.kernel import SqliteKernel
from lise.models import normalize_entity_name
from lise.resolve import split_condition

TIERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("exact", ("system", "intervention", "outcome", "direction")),
    ("finding", ("system", "intervention", "outcome")),
    ("pair", ("intervention", "outcome")),
)


def _text(value: object) -> str:
    return " ".join(str(value or "").lower().split())


def _tier(claims: list[tuple[str, dict[str, Any]]], fields: tuple[str, ...], papers: dict) -> dict:
    groups: dict[tuple[str, ...], list[tuple[str, str, str]]] = defaultdict(list)
    for claim_id, payload in claims:
        facets = payload.get("facets") or {}
        key = tuple(_text(facets.get(field)) for field in fields)
        if not any(key):
            continue
        paper = papers.get(str(payload.get("paper_id") or ""), {})
        groups[key].append(
            (str(paper.get("published_at") or ""), str(paper.get("pmcid") or ""), claim_id)
        )
    multi = [owners for owners in groups.values() if len(owners) > 1]
    return {
        "keys": len(groups),
        "keys_with_several_claims": len(multi),
        "claims_in_those_keys": sum(len(owners) for owners in multi),
        "keys_spanning_papers": sum(len({pmcid for _, pmcid, _ in owners}) > 1 for owners in multi),
        "keys_spanning_dates": sum(
            len({day for day, _, _ in owners if day}) > 1 for owners in multi
        ),
    }


def _entity_names(corpus: Any) -> list[tuple[str, str]]:
    """Every corpus entity name, longest first, so the widest phrase wins."""
    names = [
        (normalize_entity_name(name), node_id) for _, name, node_id in corpus.all_entity_names()
    ]
    names.sort(key=lambda item: -len(item[0]))
    return names


def _entity_in(names: list[tuple[str, str]], value: str) -> str | None:
    """The one entity whose name appears as a phrase in the value, or None."""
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


def _conditions(
    claims: list[tuple[str, dict[str, Any]]], corpus: Any, papers: dict
) -> dict[str, Any]:
    """Group by the arm entity and the outcome entity the facet values name.

    This is the most generous defensible matcher: a value names an entity when
    that entity's name appears in it as a phrase, and the intervention is split
    into arm and comparator first. It is a measurement, not product semantics.
    """
    names = _entity_names(corpus)
    groups: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    for _, payload in claims:
        facets = payload.get("facets") or {}
        arm, _ = split_condition(str(facets.get("intervention") or ""))
        arm_node = _entity_in(names, arm)
        outcome_node = _entity_in(names, str(facets.get("outcome") or ""))
        if not arm_node or not outcome_node:
            continue
        paper = papers.get(str(payload.get("paper_id") or ""), {})
        groups[(arm_node, outcome_node)].add(
            (str(paper.get("published_at") or ""), str(paper.get("pmcid") or ""))
        )
    labels = {
        node_id: str(node.payload.get("label") or node_id)
        for node_id in {node for key in groups for node in key}
        if (node := corpus.get(node_id)) is not None
    }
    clusters = [
        {
            "intervention": labels.get(key[0], key[0]),
            "outcome": labels.get(key[1], key[1]),
            "papers": sorted({pmcid for _, pmcid in owners}),
            "dates": sorted({day for day, _ in owners if day}),
        }
        for key, owners in groups.items()
        if len({pmcid for _, pmcid in owners}) > 1
    ]
    return {
        "keys": len(groups),
        "keys_spanning_papers": len(clusters),
        "keys_spanning_dates": sum(
            len({day for day, _ in owners if day}) > 1 for owners in groups.values()
        ),
        "clusters": clusters,
    }


def _canonical_pair(
    claims: list[tuple[str, dict[str, Any]]], corpus: Any, papers: dict
) -> dict[str, Any]:
    owners: dict[str, set[str]] = defaultdict(set)
    for _, name, node_id in corpus.all_entity_names():
        owners[normalize_entity_name(name)].add(node_id)

    def resolve(claim_id: str, value: object, mentions: dict[str, set[str]]) -> str | None:
        raw = str(value or "").strip()
        if not raw:
            return None
        name = normalize_entity_name(raw)
        nodes = owners.get(name, set())
        if len(nodes) == 1:
            return "node:" + next(iter(nodes))
        touched = nodes & mentions.get(claim_id, set())
        return "node:" + next(iter(touched)) if len(touched) == 1 else "text:" + name

    mentions: dict[str, set[str]] = {}
    groups: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
    for claim_id, payload in claims:
        if claim_id not in mentions:
            mentions[claim_id] = {link.dst_id for link in corpus.links_of(claim_id, rel="mentions")}
        facets = payload.get("facets") or {}
        pair = (
            resolve(claim_id, facets.get("intervention"), mentions),
            resolve(claim_id, facets.get("outcome"), mentions),
        )
        if any(value is None or value.startswith("text:") for value in pair):
            continue
        paper = papers.get(str(payload.get("paper_id") or ""), {})
        groups[pair].append(
            (str(paper.get("published_at") or ""), str(paper.get("pmcid") or ""), claim_id)
        )
    multi = [group for group in groups.values() if len(group) > 1]
    return {
        "keys": len(groups),
        "keys_spanning_papers": sum(len({p for _, p, _ in g}) > 1 for g in multi),
        "keys_spanning_dates": sum(len({d for d, _, _ in g if d}) > 1 for g in multi),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    with SqliteKernel(args.db) as store:
        corpus = store.corpus()
        papers = {str(node.id): node.payload for node in corpus.page(kind="paper", limit=10_000)}
        claims = [(str(node.id), node.payload) for node in corpus.page(kind="claim", limit=100_000)]
        tiers = {name: _tier(claims, fields, papers) for name, fields in TIERS}
        canonical = _canonical_pair(claims, corpus, papers)
        conditions = _conditions(claims, corpus, papers)
        report = {
            "date": date.today().isoformat(),
            "corpus": {"papers": len(papers), "claims": len(claims)},
            "tiers": tiers,
            "canonical_pair": canonical,
            "condition_entities": conditions,
            "verdict": "no prior-art substrate"
            if not any(
                [tier["keys_spanning_dates"] for tier in tiers.values()]
                + [canonical["keys_spanning_dates"], conditions["keys_spanning_dates"]]
            )
            else "prior-art substrate present",
        }
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.json is not None:
        args.json.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
