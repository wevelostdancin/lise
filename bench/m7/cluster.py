#!/usr/bin/env python3
"""Re-extract the same 22 papers with the closed outcome class and measure the cluster.

The corpus is not rewritten in place: a claim is an immutable entity, so the
vocabulary can only be measured on a corpus extracted with it. This script moves
the same papers and their artifacts into a fresh database, splits the extraction
into build/apply because the environment has no provider key, and then counts the
clusters twice on the same claims: by class (the product rule) and by the
free-text outcome entity (the rule the last measurement used). The difference is
the vocabulary effect with the extraction held constant.

  rebuild  copy papers, artifacts and entities from --source into --db
  build    write one extraction prompt per paper into --dir
  apply    compile each answer through the product seam and write the claims
  measure  cluster census: class rule vs free-text rule, and the gate report

Usage:
  python bench/m7/cluster.py --db /tmp/lise-real/v9.db rebuild --source /tmp/lise-real/expanded.db
  python bench/m7/cluster.py --db /tmp/lise-real/v9.db --dir bench/m7/outcomes build
  python bench/m7/cluster.py --db /tmp/lise-real/v9.db --dir bench/m7/outcomes apply
  python bench/m7/cluster.py --db /tmp/lise-real/v9.db --dir bench/m7/outcomes measure
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from lise.artifacts import FileArtifactStore
from lise.extract import apply_extract_batch
from lise.extractor import RawExtraction, build_extraction_prompt, compile_extract_batch
from lise.kernel import SqliteKernel
from lise.models import OUTCOME_CLASSES, EntityNode, Paper
from lise.novelty import _entity_in, _entity_names
from lise.resolve import split_condition
from lise.service import attach_entity, attach_paper, paper_text

MODEL = "hy4-flash (harness subagent, reasoning max)"


def _store(db: Path) -> FileArtifactStore:
    return FileArtifactStore(Path(f"{db}.artifacts"))


def _papers(kernel: SqliteKernel) -> list[Any]:
    return sorted(
        kernel.corpus().page(kind="paper", limit=10000),
        key=lambda node: (str(node.payload.get("published_at")), node.id),
    )


def rebuild(source: Path, db: Path) -> int:
    """Copy every paper, its artifact and every entity into a fresh corpus."""
    copied: list[dict[str, Any]] = []
    with (
        SqliteKernel(source) as old,
        SqliteKernel(db) as new,
    ):
        old_artifacts = _store(source)
        new_artifacts = _store(db)
        for node in _papers(old):
            item = node.payload
            text = paper_text(old, node, artifact_store=old_artifacts)
            if text is None:
                raise SystemExit(f"paper {node.id} has no artifact to copy")
            mapping = None
            map_sha = item.get("artifact_map_sha256")
            if isinstance(map_sha, str) and map_sha:
                mapping = json.loads(old_artifacts.get(map_sha))
            paper = Paper(
                title=str(item.get("title") or ""),
                authors=tuple(str(name) for name in item.get("authors") or ()),
                year=int(item.get("year") or 0),
                abstract=str(item.get("abstract") or ""),
                pmid=item.get("pmid"),
                pmcid=item.get("pmcid"),
                doi=item.get("doi"),
                openalex_id=item.get("openalex_id"),
                source=str(item.get("source") or "manual"),
                retrieved_at=str(item.get("retrieved_at") or ""),
                published_at=str(item.get("published_at") or ""),
                license=str(item.get("license") or ""),
                allowed_use=str(item.get("allowed_use") or "unknown"),
                is_retracted=bool(item.get("is_retracted")),
                retraction_checked_at=item.get("retraction_checked_at"),
                arxiv_id=item.get("arxiv_id"),
                local_id=item.get("local_id"),
            )
            new_id = attach_paper(
                new,
                paper,
                session_id="m7",
                artifact_store=new_artifacts,
                artifact_text=text,
                artifact_map=mapping,
                run_id="m7-rebuild",
            )
            copied.append(
                {
                    "pmcid": paper.pmcid,
                    "old": node.id,
                    "new": new_id,
                    "chars": len(text),
                    "map": bool(mapping),
                }
            )
        entities = 0
        for node in old.corpus().page(kind="entity", limit=100000):
            item = node.payload
            attach_entity(
                new,
                EntityNode(
                    type=str(item["type"]),
                    label=str(item["label"]),
                    curie=item.get("curie"),
                    aliases=tuple(str(name) for name in item.get("aliases") or ()),
                    source=str(item.get("source") or "manual"),
                    license=str(item.get("license") or ""),
                ),
                session_id="m7",
                run_id="m7-rebuild",
            )
            entities += 1
    print(
        json.dumps(
            {
                "papers": len(copied),
                "entities": entities,
                "same_id": sum(row["old"] == row["new"] for row in copied),
            },
            indent=1,
        )
    )
    for row in copied:
        print(
            f"  {row['pmcid']} {row['old'][:8]} -> {row['new'][:8]} {row['chars']} chars map={row['map']}"
        )
    return 0


def build(db: Path, out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = []
    with SqliteKernel(db) as kernel:
        for node in _papers(kernel):
            prompt = build_extraction_prompt(kernel, node.id, artifact_store=_store(db))
            pmcid = str(node.payload.get("pmcid"))
            body = "\n\n".join(f"### {m['role']}\n{m['content']}" for m in prompt.messages)
            (out / f"{pmcid}.prompt.md").write_text(body, encoding="utf-8")
            manifest.append(
                {
                    "pmcid": pmcid,
                    "paper_id": node.id,
                    "title": str(node.payload.get("title") or ""),
                    "published_at": str(node.payload.get("published_at") or ""),
                    "prompt_version": prompt.prompt_version,
                    "schema_sha256": prompt.schema_sha256,
                    "truncated": prompt.truncated,
                    "prompt_chars": len(body),
                }
            )
    (out / "extract-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(json.dumps({"prompts": len(manifest), "chars": sum(m["prompt_chars"] for m in manifest)}))
    return 0


def apply(db: Path, out: Path) -> int:
    manifest = json.loads((out / "extract-manifest.json").read_text(encoding="utf-8"))
    report: list[dict[str, Any]] = []
    with SqliteKernel(db) as kernel:
        for item in manifest:
            pmcid = str(item["pmcid"])
            prompt = build_extraction_prompt(
                kernel, str(item["paper_id"]), artifact_store=_store(db)
            )
            answer = (out / f"{pmcid}.answer.json").read_text(encoding="utf-8")
            batch = compile_extract_batch(
                prompt,
                RawExtraction(raw_json=answer, model=MODEL),
                session_id="m7",
                run_id=f"m7-{pmcid}",
            )
            written = apply_extract_batch(kernel, batch, artifact_store=_store(db))
            report.append(
                {
                    "pmcid": pmcid,
                    "claims": len(written.claims),
                    "rejected": [
                        {"index": r.index, "reason": r.reason[:160]} for r in batch.rejected
                    ],
                }
            )
    (out / "apply-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "claims": sum(row["claims"] for row in report),
                "rejected": sum(len(row["rejected"]) for row in report),
            }
        )
    )
    return 0


def _legacy_key(names: list[tuple[str, str]], claim: Any) -> tuple[str, str] | None:
    """The cluster rule the last measurement used: arm entity and outcome entity."""
    facets = claim.payload.get("facets") or {}
    arm, _ = split_condition(str(facets.get("intervention") or ""))
    arm_node = _entity_in(names, arm)
    outcome_node = _entity_in(names, str(facets.get("outcome") or ""))
    return (arm_node, outcome_node) if arm_node and outcome_node else None


def _census(
    kernel: SqliteKernel,
    class_of: Any,
    out: Path,
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Count clusters under two keys over one set of claims.

    class_of(claim) returns the closed class, or "" when the claim has none. The
    free-text key is computed for every claim as well, so both counts share one
    denominator and the difference between them is the vocabulary rather than a
    different selection of claims.
    """
    corpus = kernel.corpus()
    names = _entity_names(corpus)
    labels = {
        node.id: str(node.payload.get("label") or "")
        for node in corpus.page(kind="entity", limit=100000)
    }
    papers = {node.id: node.payload for node in corpus.page(kind="paper", limit=10000)}
    claims = sorted(
        corpus.page(kind="claim", limit=100000),
        key=lambda node: (
            str(papers[str(node.payload.get("paper_id"))].get("published_at") or ""),
            node.id,
        ),
    )
    classes: Counter[str] = Counter()
    by_class: Counter[tuple[str, ...]] = Counter()
    by_text: Counter[tuple[str, ...]] = Counter()
    members: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    arm_failed = 0
    rows: list[dict[str, Any]] = []
    for claim in claims:
        facets = claim.payload.get("facets") or {}
        outcome = str(facets.get("outcome") or "")
        outcome_class = class_of(claim)
        classes[outcome_class or "-"] += 1
        arm, _ = split_condition(str(facets.get("intervention") or ""))
        arm_node = _entity_in(names, arm)
        if arm_node is None:
            arm_failed += 1
        key: tuple[str, ...] | None = None
        if arm_node is not None and outcome_class in OUTCOME_CLASSES and outcome_class != "other":
            key = (f"intervention:{arm_node}", f"outcome_class:{outcome_class}")
        if key is None:
            outcome_node = _entity_in(names, outcome)
            if arm_node is not None and outcome_node is not None:
                key = (f"intervention:{arm_node}", f"outcome:{outcome_node}")
        outcome_node = _entity_in(names, outcome)
        legacy = (arm_node, outcome_node) if arm_node and outcome_node else None
        paper = papers.get(str(claim.payload.get("paper_id") or ""), {})
        row = {
            "claim_id": claim.id,
            "pmcid": str(paper.get("pmcid") or ""),
            "published_at": str(paper.get("published_at") or ""),
            "outcome": outcome,
            "outcome_class": outcome_class,
            "direction": str(facets.get("direction") or ""),
            "cluster": list(key) if key is not None else None,
            "free_text_cluster": list(legacy) if legacy is not None else None,
        }
        rows.append(row)
        if key is not None:
            by_class[key] += 1
            members.setdefault(key, []).append(row)
        if legacy is not None:
            by_text[legacy] += 1

    def named(key: tuple[str, ...], count: int) -> dict[str, Any]:
        paper_ids = {row["pmcid"] for row in members.get(key, [])}
        days = sorted(row["published_at"] for row in members.get(key, []) if row["published_at"])
        measured = key[1].split(":", 1)[1]
        return {
            "arm": labels.get(key[0].removeprefix("intervention:"), key[0]),
            "measures": labels.get(measured, measured)
            if key[1].startswith("outcome:")
            else measured,
            "claims": count,
            "papers": len(paper_ids),
            "first": days[0] if days else "",
            "last": days[-1] if days else "",
        }

    report = {
        **meta,
        "papers": len(papers),
        "claims": len(claims),
        "classes": dict(sorted(classes.items(), key=lambda kv: (-kv[1], kv[0]))),
        "other_share": round(classes.get("other", 0) / max(1, len(claims)), 3),
        "arm_failed": arm_failed,
        "claims_in_a_class_cluster": sum(by_class.values()),
        "claims_in_a_free_text_cluster": sum(by_text.values()),
        "multi_claim_class_clusters": sum(1 for count in by_class.values() if count > 1),
        "clusters_by_class": [
            named(key, count)
            for key, count in sorted(by_class.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
        ],
        "clusters_by_free_text": [
            {
                "arm": labels.get(key[0], key[0]),
                "outcome": labels.get(key[1], key[1]),
                "claims": count,
            }
            for key, count in sorted(by_text.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
        ],
        "rows": rows,
    }
    (out / "cluster-census.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                key: value
                for key, value in report.items()
                if key not in {"rows", "clusters_by_class", "clusters_by_free_text"}
            },
            ensure_ascii=False,
            indent=1,
        )
    )
    for item in report["clusters_by_class"][:6]:
        print(
            f"  {item['claims']:3d} claims / {item['papers']} papers  {item['arm']} | {item['measures']}"
        )
    return report


def measure(db: Path, out: Path) -> dict[str, Any]:
    """Census of a corpus that carries the class itself."""
    with SqliteKernel(db) as kernel:
        return _census(
            kernel,
            lambda claim: str((claim.payload.get("facets") or {}).get("outcome_class") or ""),
            out,
            {"db": str(db), "class_source": "facet"},
        )


def posthoc(db: Path, out: Path, mappings: list[Path]) -> dict[str, Any]:
    """Census of a corpus whose class was assigned after the fact, by a model.

    The mapping is a bench artifact: a model read every distinct outcome string
    and named its class, so the corpus stays untouched and the same claims can
    be clustered twice. This is the vocabulary effect alone, with no
    re-extraction between the two counts.
    """
    mapping: dict[str, str] = {}
    for path in mappings:
        data = json.loads(path.read_text(encoding="utf-8"))
        mapping.update({str(key): str(value) for key, value in data["mapping"].items()})
    with SqliteKernel(db) as kernel:
        return _census(
            kernel,
            lambda claim: mapping.get(
                str((claim.payload.get("facets") or {}).get("outcome") or ""), ""
            ),
            out,
            {"db": str(db), "class_source": "posthoc", "mapped_outcomes": len(mapping)},
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--dir", type=Path)
    parser.add_argument("--mapping", type=Path, action="append", default=None)
    parser.add_argument("action", choices=("rebuild", "build", "apply", "measure", "posthoc"))
    args = parser.parse_args(argv)
    if args.action == "rebuild":
        if args.source is None:
            raise SystemExit("rebuild needs --source")
        return rebuild(args.source, args.db)
    if args.dir is None:
        raise SystemExit(f"{args.action} needs --dir")
    args.dir.mkdir(parents=True, exist_ok=True)
    if args.action == "build":
        return build(args.db, args.dir)
    if args.action == "apply":
        return apply(args.db, args.dir)
    if args.action == "measure":
        measure(args.db, args.dir)
        return 0
    if not args.mapping:
        raise SystemExit("posthoc needs --mapping")
    posthoc(args.db, args.dir, list(args.mapping))
    return 0


if __name__ == "__main__":
    sys.exit(main())
