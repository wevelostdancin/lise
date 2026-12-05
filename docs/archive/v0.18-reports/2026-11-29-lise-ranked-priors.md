# LISE — иерархический prior art: уровень вместо «есть/нет»

**Сессия:** 29.11.2026. Продолжение M4: реализовать fallback, который не
уничтожает prior art, а называет его силу.

---

## 1. Что изменено

- `lise.novelty.PRIOR_LEVELS = ("exact", "arm_endpoint", "broad")`;
- `ranked_prior_claims` отдаёт каждого prior'а **один раз на сильнейшем
  уровне**: точная комбинация плеча + конечная точка → то же плечо и точка без
  комбинации → широкий ключ плечо+класс;
- `PriorClaim.level` (по умолчанию `broad`, чтобы старые конструкторы не
  врали о своей силе);
- `prepare_novelty` использует `ranked_prior_claims`: exact prior'ы идут
  первыми, broad — fallback;
- `prior_claims` и `cluster_key` не менялись: это широкий уровень для
  обратной совместимости и census;
- в bench-метрике `cross_model.py` `false_novel` теперь считается **только по
  exact-уровню**, а `novel_with_broader_prior` — отдельное число.

5 новых тестов: exact перед broad, endpoint разводит exact, arm+endpoint без
комбинации, `prepare_novelty` использует ranked, закрытый словарь уровней.

## 2. Пересчёт на 24 claim'ах (без вызова модели)

Вердикты модели оставлены как есть; пересчитаны только prior'ы по уровням:

| | было (broad) | стало (exact) |
|---|---:|---:|
| novel | 10 | 10 |
| false-novel | **10** | **0** |
| novel, у которого prior есть только на broader-уровне | — | **10** |

**Ноль exact-false-novel — не победа.** Ни у одного из десяти `novel` нет
exact-prior'а: все комбинации и конечные точки действительно новые на своём
уровне. Но у всех десяти есть same-direction prior на `arm_endpoint` или
`broad`. То есть число не исчезло — оно переехало в `novel_with_broader_prior`
(10/10).

Это и есть смысл уровней: «новизна комбинации» и «известность эффекта» — два
разных утверждения, и теперь отчёт их различает, а не смешивает в один
false-novel.

## 3. Что это не доказывает

- модель **не видела** меток уровня: промпт по-прежнему печатает только текст
  prior'а, поэтому вердикты не пересняты; пересчёт — это смена метрики, а не
  повторный суд;
- порядок prior'ов изменился (exact первыми), и это может изменить вердикты —
  нужен повторный прогон;
- 24 claim'а, один кластер, `variants=1`; stability не измерена;
- `exact`-ключ — эвристика (co-intervention по тексту, endpoint по словарю);
  она проверена юнит-тестами, но не человеком.

## 4. Следующий шаг

1. Повторить novelty на тех же 24 claim'ах с ranked-prior'ами (промпт уже
   содержит exact первыми) и сравнить вердикты: сколько `novel` стало
   `known/contested` от более релевантного порядка.
2. Затем — 20–30 claim'ов, `variants=3` для stability.
3. Если `novel_with_broader_prior` остаётся высоким, следующий рычаг —
   показывать модели уровень prior'а, а не только порядок.

## 5. Проверки

```bash
.venv/bin/ruff check src tests                 # All checks passed
.venv/bin/ruff format --check src tests        # 96 files already formatted
.venv/bin/mypy src                             # 49 files, no issues
.venv/bin/python -m pytest tests/ -q           # 1246 passed
```
