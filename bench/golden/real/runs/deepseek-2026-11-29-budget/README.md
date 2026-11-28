# Live run: budget (2026-11-29)

Model: `deepseek/deepseek-v4.1-flash-1017 (polza)`. Prompt version: `0b776ec87dee` — bounded to 8, one claim per outcome, authors' summary sentence allowed, study_type defined.

One fresh call per paper, no retries, `cached=false` in every report. These batches are the
audit trail for the numbers in `bench/results-live-2026-11-29.json`; they are not a golden
set and carry no annotation.

| case | claims | rejected | prompt/completion tokens |
|---|---:|---:|---:|
| pmc11547919 | 8 | 0 | 9380/5150 |
| pmc13656753 | 7 | 0 | 8892/8176 |
| pmc13661952 | 8 | 0 | 8844/9204 |
| pmc13716009 | 8 | 0 | 9319/8164 |
| pmc13724396 | 8 | 0 | 8986/2965 |
| pmc13773271 | 8 | 0 | 8845/6114 |
| pmc13774026 | 8 | 0 | 8435/5347 |
| pmc13791180 | 7 | 1 | 8798/6894 |

Scoring: `lise eval arena --golden bench/golden/real/facets.json --a <this dir>
--match-quotes contains --no-extra`.
