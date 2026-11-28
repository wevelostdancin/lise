# Live run: cross-model budget (2026-11-29)

Model: `xiaomi/mimo-v2.6-pro`. Prompt version: `0b776ec87dee` — the same shipped prompt as `deepseek-2026-11-29-budget`, run on a second model to test
whether the matched gap belongs to the annotations or to the model.

One call per paper, no retries. Batches are an audit trail, not a golden set.

| case | claims | rejected | prompt/completion tokens | cached |
|---|---:|---:|---:|---|
| pmc11547919 | 8 | 0 | 10285/3531 | False |
| pmc13656753 | 8 | 0 | 9678/4755 | True |
| pmc13661952 | 8 | 0 | 10125/4479 | False |
| pmc13716009 | 8 | 0 | 9626/9411 | False |
| pmc13724396 | 8 | 0 | 9879/4674 | False |
| pmc13773271 | 8 | 0 | 9445/6625 | False |
| pmc13774026 | 8 | 0 | 9051/4823 | False |
| pmc13791180 | 8 | 0 | 9612/10831 | False |

Scoring: `lise eval arena --golden bench/golden/real/facets.json --a <this dir> --match-quotes contains --no-extra`.
