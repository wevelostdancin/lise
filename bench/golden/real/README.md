# Реальный golden set (L5)

8 настоящих статей открытого доступа из Europe PMC (JATS full text, только CC BY),
35 claim'ов. Разметка фасетов — **Gemini 4 Argon**: это модельная разметка, а не
человеческая истина; набор нужен как регрессионная база на реальных текстах, а не
как эталон интеллекта модели.

| файл | что внутри |
|---|---|
| `facets.json` | golden v1: кейс = PMCID, claim'ы с дословными цитатами и фасетами |
| `papers.json` | PMCID, DOI, лицензия, дата, digest артефакта, длина текста и промпта |
| `verify.py` | проверяет каждую цитату по артефакту корпуса и по префиксу промпта |
| `runs/<model>/` | live-прогоны `extract-claims --out`: по батчу на статью |

## Почему `paper` пуст

Формат v1 держит текст статьи в поле `paper`, чтобы `load_golden` проверял
«цитата — подстрока статьи». Здесь это поле пустое: полный текст реальной статьи
(~40k символов) — объёмные данные, их место в артефакте, а не в git. Ту же
проверку делает `verify.py` — по тексту, который реально лежит в корпусе, и по
префиксу, который реально видел extractor.

## Воспроизведение

```bash
DB=/tmp/real.db
uv run lise ingest --db "$DB" --session real \
  --id pmcid:PMC13656753 --id pmcid:PMC13774026 --id pmcid:PMC11547919 \
  --id pmcid:PMC13773271 --id pmcid:PMC13661952 --id pmcid:PMC13724396 \
  --id pmcid:PMC13716009 --id pmcid:PMC13791180

uv run python bench/golden/real/verify.py --db "$DB"
# 8 cases, 35/35 quotes verified

# модель берётся из --model/LISE_LLM_MODEL, ключ — из LISE_LLM_API_KEY
uv run lise extract-claims --db "$DB" --session real --paper <paper-id> \
  --run-id real-<model>-<case> --timeout 300 --out runs/<model>/<case>.json

uv run lise score-facets --golden bench/golden/real/facets.json \
  --case pmc13656753 --batch runs/<model>/pmc13656753.json --coverage
uv run lise eval arena --golden bench/golden/real/facets.json --a runs/<model>
```

## Первый live-прогон

Модель: `deepseek/deepseek-v4.1-flash-1017` (Polza), 2026-11-28, prompt_version
`5454d9db213d`, один вызов на статью, без повторов. Батчи — в `runs/deepseek/`,
отказы — в `runs/deepseek/refused.json`.

| кейс | тип | matched/expected | direction | study_type | лишних claim'ов |
|---|---|---|---|---|---|
| pmc13656753 | rct | 5/5 | 5/5 | 5/5 | 15 |
| pmc13774026 | meta_analysis | 5/5 | 2/4 | 3/5 | 77 |
| pmc11547919 | in_vivo (meta) | 4/4 | 3/4 | 4/4 | 63 |
| pmc13661952 | observational | 2/4 | 1/3 | 1/4 | 30 |
| pmc13724396 | case_report | 4/4 | 2/3 | 4/4 | 84 |
| pmc13773271 | in_vitro | отказ | — | — | — |
| pmc13716009 | modeling | отказ | — | — | — |
| pmc13791180 | ex_vivo | отказ | — | — | — |

Агрегат по восьми кейсам (`eval arena --match-quotes contains --no-extra`):
matched 20/35, micro-F1 **0.2846**; F1 по фасетам: `study_type` 0.64,
`direction` 0.59, `intervention` 0.24, `outcome` 0.04, `sample_size` 0.00,
`system` 0.00; 269 лишних claim'ов (модель выдаёт 20–80 claim'ов на статью
против 4–5 размеченных).

Что это значит:

- **Закрытые фасеты работают**: `study_type` и `direction` — 0.59–0.64 F1 на
  реальных текстах, это осмысленный сигнал.
- **Свободный текст — нет**: `system`, `outcome`, `sample_size` почти всегда
  `missed`/`wrong`, потому что сравнение идёт символ в символ. Это ровно тот
  предел, который зафиксирован в CONTRACT (`exact` измеряет каноничность
  формулировки); `token_f1` — следующий шаг, теперь для него есть данные.
- **Переизвлечение**: 269 лишних claim'ов. `--no-extra` не штрафует их в F1
  (golden — выборка, а не исчерпывающий список), но `claims.extra` показывает
  масштаб; экстрактору нужен лимит/отбор — отдельное решение.
- **Атомарность батча**: 3 из 8 ответов отклонены целиком из-за одной
  недословной цитаты (claim[13], claim[57], claim[9]). Контракт прав — цитата
  либо дословна, либо нет, — но на длинных статьях модели нужен repair-loop на
  хосте; без него треть прогонов теряется.
- **Сравнение цитат**: `--match-quotes contains` поднял matched с 6/22 до 20/22
  на скомпилированных кейсах: модель цитирует более длинный спанон, содержащий
  размеченное предложение. `exact` остаётся дефолтом v0.11.

## Ограничения

- Разметка модельная: числа ниже — согласие с Gemini 4 Argon, не с экспертом.
- Свободные фасеты (`system`, `intervention`, `outcome`, `sample_size`)
  сравниваются точно, символ в символ: «24 rats» и «24 adult albino rats» — разные
  значения. `direction` и `study_type` — закрытые словари, они и есть честная
  часть замера.
- 3 из 8 статей длиннее лимита промпта (40k символов) и обрезаны; цитаты вне
  префикса в набор не попадают — это проверяет `verify.py`.
- n = 8 статей; это не статистика, а первый честный замер на реальных текстах.
