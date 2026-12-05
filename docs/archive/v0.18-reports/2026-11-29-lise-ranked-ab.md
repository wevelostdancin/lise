# LISE — A/B ranked prior art: один novel стал known

**Сессия:** 29.11.2026. Проверка не метрики, а поведения: меняет ли ranked-порядок
prior'ов вердикт судьи.

---

## 1. Постановка

Тот же манифест 24 claim'ов, hy4 flash `max`, один вариант вопроса
(`variants=1`). «До» — старый прогон с broad-порядком prior'ов (по дате);
«после» — `prepare_novelty` с ranked-порядком (exact → arm_endpoint → broad).

Цель — 8 claim'ов; два вызова упали по таймауту провайдера, **судились 6**.
Это пилот A/B, а не финальный замер.

## 2. Результат

| переход | claim'ов |
|---|---:|
| novel → known | **1** |
| novel → novel | 3 |
| known → known | 1 |
| incomplete → known (повтор) | 1 |
| **всего** | **6** |

- exact-false-novel после: **0**;
- novel с prior только на broader-уровне: **3**;
- до (старая broad-метрика): 4 false-novel на этих же claim'ах.

## 3. Что именно сдвинулось

Claim `2ee9b209` — «KD did not significantly change the number of pulmonary
metastatic nodules in MMTV-PyMT mice» — раньше был `novel`. После ranked-
порядка модель говорит `known` и цитирует **arm_endpoint**-prior:

> Earlier claim 1 already reported that microscopic lung metastatic nodule
> measurements in ketogenic-diet groups were only non-significantly different
> from standard diet, matching the null finding.

В списке из 20 prior'ов этот claim стоял седьмым по дате, но первым по уровню
(arm_endpoint). Ranked-порядок вынес его наверх — и вердикт изменился. Это не
пересчёт метрики: модель **увидела** релевантный prior, который раньше тонул
среди broad-записей.

## 4. Отдельный ranked-прогон 12 claim'ов (не A/B)

Параллельно завершился кросс-модельный ranked-прогон на 12 claim'ах при
`reasoning_effort=low`: known 5, novel 3, unstable 2, ошибки 2, согласие 0.90,
exact-false-novel 0, novel_with_broader_prior 3. Он **не сравнивается** с
max-бейзлайном как A/B: другой бюджет рассуждения, поэтому сдвиги нельзя
приписать только ranked-порядку. Числа лежат в
`bench/results-m4-novelty-ranked-2026-11-29.json`; это отдельный ranked-замер,
а не доказательство эффекта.

## 5. Что осталось novel

Три claim'а остались `novel`, и у всех есть same-direction prior только на
`arm_endpoint`/`broad`:

- `b9d0129e` — triple therapy KD+CP+MET (4 arm_endpoint, 12 broad);
- `33b4b52f` — KD + HBO2T, spleen bioluminescence (1/6);
- `3d7ecd59` — ex vivo organ bioluminescence (0/7, только broad).

Это и есть честный остаток: комбинации и конечные точки, для которых точного
prior'а нет. Их нельзя назвать false-novel на exact-уровне; это «novel с
broader prior» — отдельная категория.

## 6. Пределы

- n = 6, два таймаута; один прогон; одна модель; `variants=1`;
- «до» — старый прогон на другой конфигурации (max, broad-порядок), но тот же
  манифест; сравнение по claim'ам;
- ranked-порядок меняет и состав списка при `limit=20` (exact/arm_endpoint
  вытесняют broad), поэтому сдвиг вердикта — совместный эффект порядка и
  состава;
- stability не измерена.

## 7. Следующий шаг

1. 20–30 claim'ов, ranked-порядок, hy4 max; считать `novel→known` и
   `novel_with_broader_prior`.
2. Stability: `variants=3` только для `novel`/спорных (совет mimo), а не на
   всём сете.
3. Если `novel_with_broader_prior` остаётся высоким — показать модели уровень
   prior'а явно.

## 8. Воспроизведение

```bash
.venv/bin/python bench/m7/rerun_ranked.py --db /tmp/lise-real/m6.db \
  --manifest /tmp/novelty-manifest.json --limit 8 \
  --model tencent/hy4-flash --reasoning-effort max --timeout 120 --workers 3 \
  --json bench/results-m4-novelty-ranked-hy4-2026-11-29.json
.venv/bin/python bench/m7/ab_ranked.py \
  --before bench/results-m4-novelty-24-2026-11-29.json \
  --after bench/results-m4-novelty-ranked-hy4-2026-11-29.json \
  --json bench/results-novelty-ab-2026-11-29.json
```
