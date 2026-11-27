bench/golden/facets.json — живой пример формата golden set v1 для `lise.score`.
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
