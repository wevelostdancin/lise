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
strings with no entity behind them.  One comparator vocabulary is the next step;
until then the recall ceiling is set by that vocabulary, not by the verifier.

## Running

```bash
uv run python bench/conflict/build_gold.py --db /tmp/lise-real/m6.db
uv run python bench/conflict/check.py --db /tmp/lise-real/m6.db
uv run python bench/conflict/check.py --db /tmp/lise-real/m6.db --json
```
