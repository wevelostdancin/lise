# Conflict corpus: ketogenic diet and tumour burden

An open, already-licensed corpus (m6.db: 50 PMC articles, every one admitted by
the licence gate) contains a natural conflict cluster: a ketogenic diet against
tumour growth across 20 papers and a dozen tumour models, with opposing
directions.  This directory turns that cluster into a gold set and a checker, so
the corpus scan has something to be measured against without waiting for a new
review whose trials happen to be CC BY.

## What is here

- `ground_truth_pairs.json` — 20 studies and 32 same-study-type gold pairs out of
  51 opposite-direction pairs: each pair is two papers whose majority direction
  on tumour burden is opposite (decrease against no_effect, increase against
  no_effect, or increase against decrease).  The axis is `population`: the diet
  and the outcome agree, the model does not.
- `build_gold.py` — rebuilds the manifest from a corpus by that rule.
- `check.py` — runs `corpus_conflicts` and reports recall, extra and missing
  paper pairs.
- `rebuild_corpus.py` — rebuilds an offline measurement corpus from the
  extraction artifacts that are checked in (`bench/m6`, `bench/m7`), because
  `m6.db` lived in `/tmp` and is not part of the repository.

## Honest limits

The label is **derived, not expert-annotated**: a paper with mixed claims is
reduced to its majority.  "Extra" pairs are therefore not automatically wrong —
a minority claim can form a real pair the gold rule cannot see — and each extra
needs a hand check.  The current one known false positive is an extraction error:
a claim about body weight was given `outcome_class: tumor_burden`.

## Current measurement (m6.db, 29.11)

| metric | value |
|---|---|
| claims scanned | 723 |
| gold pairs | 32 |
| paper pairs reported | 88 |
| recall | **11/32 = 0.344** |
| extra (candidates, hand check) | 77 |
| missing | 21 |

The gold set keeps only pairs of the same study type: mixing an observational
cohort with a mouse experiment is a scope difference for a reason, and calling
that a missed conflict was wrong.  The remaining 21 misses are not the arm: the
builder only keeps claims whose arm resolves to an entity, so every gold pair
already shares the same arm node.  They miss on the comparator, where "standard
diet", "standard diet (SD)", "SD-UR" and "standard rodent chow" are different
strings with no entity behind them.  That gap is closed by the condition
vocabulary (I7, below), not by the verifier.

## Rebuilding the corpus offline

`m6.db` is gone with `/tmp`; the extraction output of the same papers is
checked in.  `rebuild_corpus.py` turns it back into a SQLite corpus (no model,
no network) so the checker keeps measuring something:

```bash
uv run python bench/conflict/rebuild_corpus.py --out /tmp/lise-real/conflict.db
uv run python bench/conflict/check.py --db /tmp/lise-real/conflict.db
```

The fixture has 805 claims over 49 papers and reproduces the published baseline
within extraction noise: **9/32 recall**, 86 reported paper pairs, 77 extra
(m6.db: 11/32, 88, 77).  Two gold pairs depend on a paper only the M7
re-extraction carries, so the baseline is two pairs lower, not different in
kind.  A gold set can be re-derived from the fixture itself with
`build_gold.py --out /tmp/lise-real/gold-fixture.json` (34 pairs, baseline
9/34).

## Condition vocabulary (I7)

`lise seed-conditions` attaches the curated vocabulary
(`src/lise/data/conditions.json`) to a corpus: the comparators `standard diet`
(aliases `SD-UR`, `normal diet`, the chow spellings), `vehicle` and
`placebo`, plus the diet forms (`ketogenic diets`, `KetoCal`, `HFKD`,
`VLCKD`, `ketogenic paste`, `nutritional ketosis`).  Name matching also folds
plurals (`lise.matching.match_form`), so "ketogenic diets" and "ketogenic diet"
are one condition without an alias.

```bash
cp /tmp/lise-real/conflict.db /tmp/lise-real/conflict-vocab.db
uv run lise seed-conditions --db /tmp/lise-real/conflict-vocab.db --session i7
uv run python bench/conflict/check.py --db /tmp/lise-real/conflict-vocab.db
```

| metric | baseline | with vocabulary |
|---|---|---|
| recall (m6-derived gold) | 9/32 | **25/32 = 0.781** |
| missing | 23 | **7** |
| paper pairs reported | 86 | 186 |
| extra (candidates, hand check) | 77 | 161 |
| gold pairs lost (positive control) | — | **0** |

The 7 remaining misses are not the comparator any more: five have a
co-intervention or a drug comparator (`MET + CP`, `KD alone`, `LCT KD`), and
two depend on the paper the fixture does not fully carry.  Extra grows with
recall but not faster: the extra-to-reported ratio moves from 0.90 to 0.87, and
every extra claim pair is a `conditional_divergence` explained by the
`population`/`co_intervention` axes — minority claims of papers the majority
rule reduces away, not a merge error.  Removing the chow spellings would lower
extra to 149 without changing recall; they are kept because a chow-fed control
is the same condition.

Novelty on the same fixture: cluster coverage is unchanged at 664/805 (its
blocker is the outcome side: 125 claims name an outcome with no class and no
entity, which a condition vocabulary cannot fix), while canonical arms rise
481 → 527, distinct cluster keys fall 269 → 248 (less fragmentation of one
condition), cross-paper keys rise 24 → 27 and claims with an earlier prior
24 → 25.

## Matcher (I8)

`lise.matching.NameIndex` is one trie over the corpus names, shared by mention
extraction, the resolver and the novelty keys; `corpus_conflicts` and the
contradiction matrix precompute a claim's facet matches once (`_FacetCache`)
instead of rescanning the index per pair.  `bench/conflict/bench_matcher.py`
compares the trie with the flat regex path it replaced: 600 names and 1000
pairs run in **15 ms against 27 199 ms**, and the live scan on the fixture with
the vocabulary drops from 2.934 s to 0.570 s with an identical output (492
pairs, 417 groups, recall 25/32).

## Running

```bash
uv run python bench/conflict/build_gold.py --db /tmp/lise-real/m6.db
uv run python bench/conflict/check.py --db /tmp/lise-real/m6.db
uv run python bench/conflict/check.py --db /tmp/lise-real/m6.db --json
```
