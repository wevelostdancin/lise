# WS1 — Provenance & License Hardening (решения A–F)

Источник: отчёт 2026-11-28, §7 (решения Gemini 4 Argon) и §8.1 (критерий WS1).
Инкремент = один пункт, ≤250 LOC src + ≤250 LOC tests, свой коммит, ворота:
ruff + format + mypy + pytest + `verify.py` (для B).

| # | Пункт | Файлы | Критерий |
|---|---|---|---|
| 1 | A. unknown/TDM fail-closed на всех дверях (+ `allow_unknown_license`, исключение `local:*`) | license.py, pipeline.py, pmc_s3.py, fulltext.py, cli.py | неизвестная лицензия = `skipped`, текст не сохраняется; local-дверь проходит |
| 2 | F. тихая деградация запрещена: `problem` обязателен, `counts()` даёт `metadata_only` vs `full_texts` | pipeline.py, cli.py | при `full_text=True` пустой `problem` ⇒ `full_text is True` |
| 3 | C. фигуры/видео не качаются по умолчанию (`include_figures`, `skipped_kind`) | supplements.py, cli.py | 59 jpg из 69 не скачиваются; discovery не теряется |
| 4 | D. `PmcOaImporter`: известный PMCID с живым артефактом → `known` без запросов | pmc_s3.py | повторный `ingest-pmc` = 0 HTTP-запросов |
| 5 | E. `require_artifact=True` по умолчанию (claim/citecheck/citecheck CLI/fidelity) | service.py, extract.py, eval.py, cli.py | claim без артефакта = `ValidationError`; legacy — явный `require_artifact=False` |
| 6 | B. перештамповка golden: digest/chars/prompt_chars + канонизация U+2009 + claim[3] | bench/golden/real/* | `verify.py` exit 0, 35/35 |

Порядок: 1 → 2 → 3 → 4 → 5 → 6 (A и F делят pipeline.py, A и C — supplements.py,
поэтому строго последовательно; B от src не зависит).

Правила провенанса не ослабляются: отказ, а не предупреждение. Каждое правило —
тест. CONTRACT.md обновляется тем же коммитом, что и поведение.

**Статус 28.11.2026:** все шесть пунктов внедрены в `main` (1021 тест,
`verify.py` 35/35, повторный `ingest-pmc` — 0 запросов). Отчёт:
[docs/reports/2026-11-28-lise-ws1-implementation.md](../reports/2026-11-28-lise-ws1-implementation.md).
