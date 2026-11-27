bench/golden/facets.json — синтетический пример формата golden set v1 для `lise.score`;
реальный набор на статьях CC BY из Europe PMC — в [real/](real/).
Набор создан моделью Gemini 4 Argon: это НЕ человеческая разметка и не ground truth.
8 кейсов / 20 claim'ов; каждая цитата — дословная подстрока поля `paper` своего кейса.
Это пример формата и regression baseline, а не бенчмарк какой-либо модели.

## Сквозной прогон

`import.py` превращает каждый кейс в локальную статью с проверенным артефактом;
после этого можно прогнать извлечение и оценку на реальном ответе модели.

```bash
DB=/tmp/golden.db
uv run python bench/golden/import.py --db "$DB" --session golden --json
# 8 cases, 20/20 quotes verified

# Идентификатор статьи берётся из вывода списка статей сессии:
uv run lise list --db "$DB" --session golden --kind paper
PAPER=<paper-id>
uv run lise extract-claims --db "$DB" --paper "$PAPER" --session golden \
  --run-id golden-run --model "$LISE_LLM_MODEL" \
  --artifacts "$DB.artifacts" --cache "$DB.llm-cache.db" --out batch.json

uv run lise score-facets --golden bench/golden/facets.json \
  --case rat-rock-phagocytosis --batch batch.json
```

`--out` пишет пакет в формате `lise.extract.parse_extract_batch`; тот же файл
принимается `score-facets` без преобразований.

## Воспроизведение без сети

Если `<db>.llm-cache.db` уже содержит ответы (он пишется при первом онлайн-прогоне),
`lise extract-claims ... --offline` воспроизводит тот же батч без ключа и без сети:
ключ кэша — (base_url, model, prompt_version, schema_sha256, digest текста, seed,
temperature), а сохранённый ответ проверяется по `response_sha256`. Арена работает
по уже сохранённым `--out` батчам и сети не требует вовсе.

## Статус замеров

- Сквозной конвейер (`import.py` → `extract-claims --out` → `score-facets` /
  `eval arena`) проверен на детерминированных батчах (oracle/lazy) и на
  mock-транспорте в тестах: 8 кейсов, 20/20 цитат сходятся с сохранёнными
  артефактами.
- Live-замер внешней LLM здесь не приводится: для него нужен `LISE_LLM_API_KEY`.
  Golden set размечен моделью, поэтому даже live-замер на нём — регрессия формата,
  а не оценка интеллекта модели.
