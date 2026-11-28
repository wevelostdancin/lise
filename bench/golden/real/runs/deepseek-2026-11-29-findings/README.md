# Live run: findings (2026-11-29)

Model: `deepseek/deepseek-v4.1-flash-1017 (polza)`. Prompt version: `5dba59c5a256` — bounded to 8, findings grain, facet wording from the text.

One fresh call per paper, no retries, `cached=false` in every report. These batches are the
audit trail for the numbers in `bench/results-live-2026-11-29.json`; they are not a golden
set and carry no annotation.

| case | claims | rejected | prompt/completion tokens |
|---|---:|---:|---:|
| pmc11547919 | 8 | 0 | 9223/4860 |
| pmc13656753 | 7 | 0 | 8735/5642 |
| pmc13661952 | 8 | 0 | 8687/5105 |
| pmc13716009 | 7 | 0 | 9162/8822 |
| pmc13724396 | 7 | 1 | 8829/5820 |
| pmc13773271 | 8 | 0 | 8688/6325 |
| pmc13774026 | 8 | 0 | 8278/5537 |
| pmc13791180 | 8 | 0 | 8641/8108 |

Scoring: `lise eval arena --golden bench/golden/real/facets.json --a <this dir>
--match-quotes contains --no-extra`.
