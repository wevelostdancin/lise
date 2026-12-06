# Pilot: lise against a human systematic review and a real lake

Two independent checks, both using real artefacts:

1. **Human ground truth (offline corpus, live model).** `human_sr_live.py` builds
   a corpus from the seven CC BY primary texts of the PLOS ONE 2016 meta-analysis
   *Anti-Tumor Effects of Ketogenic Diets in Mice* (PMC4861343), runs the real
   `ResearchSwarm` with a live model, and reports whether the agents reach the
   review's own conclusion: an overall tumour-growth-delaying effect of the
   ketogenic diet, with a weaker effect in the brain-tumour/late-start subgroup
   (MR = 0.89, HPDI [0.76, 1.04]). The human numbers live in
   `bench/corpora/human_sr/human_ground_truth.json`; the script writes
   `data/pilot/human_sr_report.json`.

The review text itself is excluded from the corpus: a blind test must not
read the answer it is being compared against.

2. **Real scale (real lake, live model).** `build_lake.py` streams a Europe PMC
   query into the product's own `LakeStore` (300k CC BY oncology works,
   2012–2026, citation-sorted), so retrieval, materialization, licence gates and
   PRISMA run on a real literature lake rather than on a fixture.

Both scripts are read-only with respect to the committed tree: everything they
write goes to `data/` (gitignored). They never print API keys: the key is taken
from `LISE_LLM_API_KEY`/`POLZA_API_KEY` or from the local DSH credential store.

## Reproduce

```bash
# 1. human ground truth, live model (≈7 full-text calls)
.venv/bin/python -m bench.pilot.human_sr_live \
  --model deepseek/deepseek-v4.1-flash-1017@provider=alibaba \
  --base-url https://polza.ai/api/v1

# 2. a real lake (network, hours; resumable)
.venv/bin/python -m bench.pilot.build_lake --db data/pilot/lake.db --max-records 300000 \
  --sort 'CITED desc' \
  --query '(TITLE_ABS:cancer OR TITLE_ABS:tumor OR TITLE_ABS:tumour OR TITLE_ABS:oncology OR TITLE_ABS:neoplasm) AND SRC:MED AND PUB_YEAR:[2012 TO 2026] AND LICENSE:"cc by"'
```

## What the pilot can and cannot show

- It shows whether the pipeline produces verified claims on real papers, whether
  the conflicts it names are real quote-checked disagreements, and whether its
  summary agrees with a human review.
- It does **not** grade extraction quality against a human per-claim label; that
  would need an adjudicated claim-level table. It also cannot see closed-access
  trials, so the lake case is limited to CC BY literature by construction.
