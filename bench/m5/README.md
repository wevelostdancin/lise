# M5: прогон фальсификатора

`run.py` делит один опыт на две половины, потому что ключа провайдера в среде
нет:

- `build` пишет по промпту на гипотезу (`live/<i>.prompt.md`) из
  детерминированного пула `prepare_falsification` — evidence-claim'ы плюс
  лексические кандидаты, без relation-меток;
- субагент харнесса (hy4-flash, reasoning max) отвечает JSON'ом в
  `live/<i>.answer.json`;
- `apply` разбирает ответ тем же `report_falsification`, что и CLI, и печатает
  отчёт; корпус не меняется;
- `record` пишет каждый разобранный отчёт попыткой: артефакт и одна строка
  аудита на гипотезу (`record_falsification`), без рёбер и версий; повторный
  прогон не добавляет дублей, потому что запись адресуется контентом и раном.

```bash
PYTHONPATH=src .venv/bin/python bench/m5/run.py --db /tmp/lise-real/relevance.db \
  --dir bench/m5/live build
# ответы субагента кладутся в live/<i>.answer.json
PYTHONPATH=src .venv/bin/python bench/m5/run.py --db /tmp/lise-real/relevance.db \
  --dir bench/m5/live apply --json bench/results-m5-2026-11-29.json
PYTHONPATH=src .venv/bin/python bench/m5/run.py --db /tmp/lise-real/relevance.db \
  --dir bench/m5/live --artifacts /tmp/lise-real/relevance.db.artifacts record
lise attempts --db /tmp/lise-real/relevance.db --hypothesis <id> \
  --artifacts /tmp/lise-real/relevance.db.artifacts
```

Результат: 3/3 гипотезы получили контрпример и границу. Разбор —
[отчёт](../../docs/reports/2026-11-29-lise-m5-falsifier.md).
