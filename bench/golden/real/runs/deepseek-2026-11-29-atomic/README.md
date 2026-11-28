# Live run: atomic (2026-11-29)

Model: `deepseek/deepseek-v4.1-flash-1017 (polza)`. Prompt version: `5454d9db213d` — unbounded 'Extract atomic claims' prompt.

One fresh call per paper, no retries, `cached=false` in every report. These batches are the
audit trail for the numbers in `bench/results-live-2026-11-29.json`; they are not a golden
set and carry no annotation.

| case | claims | rejected | prompt/completion tokens |
|---|---:|---:|---:|
| pmc11547919 | 52 |  |  |
| pmc13656753 | 36 |  |  |
| pmc13661952 | 17 |  |  |
| pmc13716009 | 47 |  |  |
| pmc13724396 | 109 |  |  |
| pmc13773271 | 29 |  |  |
| pmc13774026 | 52 |  |  |
| pmc13791180 | 76 |  |  |

Scoring: `lise eval arena --golden bench/golden/real/facets.json --a <this dir>
--match-quotes contains --no-extra`.
