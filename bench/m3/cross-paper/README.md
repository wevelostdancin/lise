# Кросс-статейный шаг M3

Что здесь лежит: три батча проверенных claim'ов и три набора суждений
релевантности, которыми проверялось, даёт ли добавление статей **третье
противоречие**.

```bash
# 1. статьи (сеть; PMC13394661 — CC BY-NC, поэтому флаг явный)
uv run lise ingest --db /tmp/lise-real/relevance.db --session m3 --id pmcid:PMC7619560
uv run lise ingest --db /tmp/lise-real/relevance.db --session m3 --id pmcid:PMC13394661 \
  --allow-non-commercial

# 2. claim'ы + evidence (цитаты проверяются по артефакту, оффсеты считает lise)
uv run python bench/m3/cross_paper.py --db /tmp/lise-real/relevance.db \
  --pmcid PMC13394661 --claims bench/m3/cross-paper/claims-bladder.json \
  --judged bench/m3/cross-paper/judged-bladder.json \
  --hypothesis "Does a ketogenic diet slow tumour growth in mice?" --run m3-select-bladder
uv run python bench/m3/cross_paper.py --db /tmp/lise-real/relevance.db \
  --pmcid PMC7619560 --claims bench/m3/cross-paper/claims-breast.json \
  --judged bench/m3/cross-paper/judged-breast.json \
  --hypothesis "Does a ketogenic diet slow tumour growth in mice?" --run m3-select-breast
uv run python bench/m3/cross_paper.py --db /tmp/lise-real/relevance.db \
  --pmcid PMC13773271 --claims bench/m3/cross-paper/claims-keto.json \
  --judged bench/m3/cross-paper/judged-keto.json \
  --hypothesis "Does a ketogenic diet slow tumour growth in mice?" --run m3-select-keto2
```

Происхождение данных: claim'ы предложил субагент по полному тексту (для
PMC7619560 текст — только аннотация, 1781 символ, это сказано в отчёте);
оффсеты посчитал lise и проверил батч по артефакту; отношения
(supports/refutes/neutral) судил другой субагент, прогоны записаны
манифестами `m3-select-*`.

Результат: 163 claim'а, 10 статей, 22 сущности, 102 mentions; на гипотезе про
кетогенную диету 50 claim'ов и 1275 пар — **0 противоречий, 63
`scope_difference`**. Почему третьего противоречия нет — в отчёте M3, §2.2.
