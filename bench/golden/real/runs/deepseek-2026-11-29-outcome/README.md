# Live run: outcome (2026-11-29)

Model: `deepseek/deepseek-v4.1-flash-1017 (polza)`. Prompt version: `fb70794d96a2` — bounded to 8, one claim per reported outcome, summary sentences rejected.

One fresh call per paper, no retries, `cached=false` in every report. These batches are the
audit trail for the numbers in `bench/results-live-2026-11-29.json`; they are not a golden
set and carry no annotation.

| case | claims | rejected | prompt/completion tokens |
|---|---:|---:|---:|
| pmc11547919 | 7 | 0 | 9267/3064 |
| pmc13656753 | 8 | 0 | 8779/6401 |
| pmc13661952 | 8 | 0 | 8731/9014 |
| pmc13716009 | 8 | 0 | 9206/6759 |
| pmc13724396 | 8 | 0 | 8873/6997 |
| pmc13773271 | 8 | 0 | 8732/8924 |
| pmc13774026 | 8 | 0 | 8322/7229 |
| pmc13791180 | 8 | 0 | 8685/7880 |

Scoring: `lise eval arena --golden bench/golden/real/facets.json --a <this dir>
--match-quotes contains --no-extra`.
