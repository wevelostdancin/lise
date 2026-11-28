# Live run: cross-model budget (2026-11-29)

Model: `tencent/hy4-flash`. Prompt version: `0b776ec87dee` — the same shipped prompt as `deepseek-2026-11-29-budget`.

This model needs `--reasoning-effort low`: at the provider default it spent all
65536 completion tokens on reasoning and returned zero content characters on the
real prompt (finish_reason=length, measured twice). With `low` the same prompt
returns JSON in about a minute.

One call per paper except `pmc11547919`: its first two attempts (in the main pass
and one retry) came back as empty content with different response digests, and the
third attempt succeeded. That case's batch here is from the third attempt; the empty
answers are recorded in the session log, not in git. Batches are an audit trail, not
a golden set.

| case | claims | rejected | prompt/completion tokens |
|---|---:|---:|---:|
| pmc11547919 | 8 | 0 | 9370/12720 |
| pmc13656753 | 8 | 0 | 8950/12153 |
| pmc13661952 | 8 | 0 | 8835/11960 |
| pmc13716009 | 8 | 0 | 9271/14824 |
| pmc13724396 | 8 | 0 | 9048/13356 |
| pmc13773271 | 8 | 0 | 8798/15034 |
| pmc13774026 | 8 | 0 | 8531/11688 |
| pmc13791180 | 8 | 0 | 8839/15102 |

Scoring: `lise eval arena --golden bench/golden/real/facets.json --a <this dir> --match-quotes contains --no-extra`.
