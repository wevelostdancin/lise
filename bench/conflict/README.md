# Conflict corpus: ketogenic diet and tumour burden

An open, already-licensed corpus (m6.db: 50 PMC articles, every one admitted by
the licence gate) contains a natural conflict cluster: a ketogenic diet against
tumour growth across 20 papers and a dozen tumour models, with opposing
directions.  This directory turns that cluster into a gold set and a checker, so
the corpus scan has something to be measured against without waiting for a new
review whose trials happen to be CC BY.

## What is here

- `ground_truth_pairs.json` — 20 studies and 51 gold pairs, each pair two papers
  whose majority direction on tumour burden is opposite (decrease against
  no_effect, increase against no_effect, or increase against decrease).  The
  axis is `population`: the diet and the outcome agree, the model does not.
- `build_gold.py` — rebuilds the manifest from a corpus by that rule.
- `check.py` — runs `corpus_conflicts` and reports recall, extra and missing
  paper pairs.

## Honest limits

The label is **derived, not expert-annotated**: a paper with mixed claims is
reduced to its majority.  "Extra" pairs are therefore not automatically wrong —
a minority claim can form a real pair the gold rule cannot see — and each extra
needs a hand check.  The current one known false positive is an extraction error:
a claim about body weight was given `outcome_class: tumor_burden`.

## Current measurement (m6.db)

| metric | value |
|---|---|
| claims scanned | 723 |
| gold pairs | 51 |
| paper pairs reported | 88 |
| recall | **12/51 = 0.235** |
| extra (candidates, hand check) | 76 |
| missing | 39 |

Missing pairs are not a matcher bug: the scan groups by the arm's entity set,
and "ketogenic diet", "KetoCal", "HFKD", "ketogenic diets" still resolve to
different keys.  Canonicalising those variants is the next step; until then the
recall ceiling is set by the vocabulary, not by the verifier.

## Running

```bash
uv run python bench/conflict/build_gold.py --db /tmp/lise-real/m6.db
uv run python bench/conflict/check.py --db /tmp/lise-real/m6.db
uv run python bench/conflict/check.py --db /tmp/lise-real/m6.db --json
```
