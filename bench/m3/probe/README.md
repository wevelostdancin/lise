# Probe: facet presence vs facet specificity

Two extractions of the same paper (PMC13773271, "Tumor cells incapable of using
ketone bodies can still grow") with the same hypothesis, judged by the same
model, applied to copies of the 163-claim corpus. The only difference is the
prompt's facet rule.

| arm | prompt rule | claims | complete | contradiction | scope_difference | insufficient_scope |
|---|---|---:|---:|---:|---:|---:|
| generic | five facets, no specificity rule | 19 | 19 | **8** | 114 | 10 |
| specific | "name the actual system, not its class" | 18 | 18 | **0** | 117 | 0 |

The generic arm put `system` = "tumor-implanted mouse models" on every claim, so
the matrix treated a slowdown in CL-13-bearing A/J mice and faster growth in
MyC-CaP-bearing FVB mice as the same conditions — eight contradictions, all
false. The specific arm names the model, and the same pairs become
`scope_difference`, which is the honest verdict.

Conclusion: completeness without discriminating power manufactures comparisons.
The matrix trusts facet equality, so a facet that names a class makes different
systems equal. With specificity in the prompt the corpus still yields no third
contradiction for the keto hypothesis: its opposing findings are different
models, and that is the answer.

Reproduce (each arm on a fresh copy of the corpus):

```bash
cd /tmp/lise-real
sqlite3 relevance.db "VACUUM INTO 'shadow.db'"
cp -R relevance.db.artifacts shadow.db.artifacts
PYTHONPATH=src .venv/bin/python bench/m3/cross_paper.py \
  --db /tmp/lise-real/shadow.db --pmcid PMC13773271 \
  --claims bench/m3/probe/claims-generic.json \
  --judged bench/m3/probe/judged-generic.json \
  --hypothesis "Does a ketogenic diet slow tumour growth in mice?" \
  --run probe-generic
PYTHONPATH=src .venv/bin/python bench/m3/facet_gap.py --db /tmp/lise-real/shadow.db
```

`claims-*.json` are the extraction output as returned (quotes verified against
the artifact text), `judged-*.json` the evidence judgements (hy4-flash for
extraction, mimo for judging, both via harness subagents with reasoning max).
