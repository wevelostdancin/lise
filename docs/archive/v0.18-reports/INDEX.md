# Архив отчётов v0.18 (2026-11-28 — 2026-11-30)

> Исторический архив: 52 отчёта трёх дней, сохранённые как есть, включая
> опровергнутые гипотезы и незакрытые критерии. Отчёты задним числом не
> редактировались. Актуальные замеры — в [bench/SCORECARD.md](../../../bench/SCORECARD.md),
> план ядра — в [docs/plans/PLAN.md](../../plans/PLAN.md).

## Как читать архив

Отчёты писались как лабораторный журнал: вопрос, метод, числа, пределы,
решение, команда воспроизведения. Часть чисел получена на корпусах в
/tmp, которых больше нет (см. отчёт Захода 0), часть — на одной-двух
моделях с малой выборкой. Поэтому числа здесь — история измерений, а не
текущая гарантия: воспроизводимые значения теперь генерируются в
bench/SCORECARD.md из JSON-квитанций.

Опровергнутые выводы не удалялись: у отчёта о канонической матрице есть
раздел Erratum, у батч-верификатора — измеренный разброс 31% / 49% / 9%,
у stability — честная оговорка, что критерий на n=4 не закрыт.

## Полный список

| файл | дата | заголовок |
|---|---|---|
| [2026-11-28-lise-session-report.md](2026-11-28-lise-session-report.md) | 2026-11-28 | LISE — отчёт сессии 28.11.2026 |
| [2026-11-28-lise-ws1-implementation.md](2026-11-28-lise-ws1-implementation.md) | 2026-11-28 | LISE — WS1 внедрён: Provenance & License Hardening |
| [2026-11-29-cogentic-audit.md](2026-11-29-cogentic-audit.md) | 2026-11-29 | Аудит статьи Cogentic (arXiv:2609.40324) и что из неё берётся в lise |
| [2026-11-29-lise-abbrev-lexicon.md](2026-11-29-lise-abbrev-lexicon.md) | 2026-11-29 | LISE — лексикон сокращений: длинная форма находит аббревиатуру |
| [2026-11-29-lise-batch-verifier.md](2026-11-29-lise-batch-verifier.md) | 2026-11-29 | LISE — батч-верификатор: один вызов, но не та же проверка |
| [2026-11-29-lise-class-matrix.md](2026-11-29-lise-class-matrix.md) | 2026-11-29 | LISE — матрица по классу исхода: три расхождения и их цена |
| [2026-11-29-lise-conditions.md](2026-11-29-lise-conditions.md) | 2026-11-29 | LISE — условия как данные: плечо, компаратор и два prior-art кластера |
| [2026-11-29-lise-contradiction-unit-review.md](2026-11-29-lise-contradiction-unit-review.md) | 2026-11-29 | LISE — второй стратегический review: единица сравнения |
| [2026-11-29-lise-corpus-expansion.md](2026-11-29-lise-corpus-expansion.md) | 2026-11-29 | LISE — расширение корпуса: +6 статей, +113 claim'ов, субстрат не появился |
| [2026-11-29-lise-entity-grounding-scout.md](2026-11-29-lise-entity-grounding-scout.md) | 2026-11-29 | LISE — разведка: канонизация сущностей, поле аналогов |
| [2026-11-29-lise-entity-grounding.md](2026-11-29-lise-entity-grounding.md) | 2026-11-29 | LISE — онтологическая привязка сущностей |
| [2026-11-29-lise-facet-gate.md](2026-11-29-lise-facet-gate.md) | 2026-11-29 | LISE — шов извлечения: пять фасетов обязательны |
| [2026-11-29-lise-facts-kill-experiment.md](2026-11-29-lise-facts-kill-experiment.md) | 2026-11-29 | LISE — проверка идеи «факты с несколькими спанами» |
| [2026-11-29-lise-falsification-record.md](2026-11-29-lise-falsification-record.md) | 2026-11-29 | LISE — запись фальсификации (P1 из аудита Cogentic) |
| [2026-11-29-lise-gemini-project-review.md](2026-11-29-lise-gemini-project-review.md) | 2026-11-29 | LISE — стратегический review от Gemini 4 Argon |
| [2026-11-29-lise-i6-license-feasibility.md](2026-11-29-lise-i6-license-feasibility.md) | 2026-11-29 | I6, feasibility: конфликтный корпус из Cochrane CD004692 упирается в лицензии |
| [2026-11-29-lise-i6-open-corpus.md](2026-11-29-lise-i6-open-corpus.md) | 2026-11-29 | I6: открытый конфликтный корпус из кето-кластера |
| [2026-11-29-lise-ideation-scout.md](2026-11-29-lise-ideation-scout.md) | 2026-11-29 | LISE — разведка: что даёт кардинальный скачок |
| [2026-11-29-lise-investigate.md](2026-11-29-lise-investigate.md) | 2026-11-29 | LISE — отчёт по гипотезе: три гипотезы, 100 % цитат |
| [2026-11-29-lise-m3-canonical-matrix.md](2026-11-29-lise-m3-canonical-matrix.md) | 2026-11-29 | LISE — M3: канонизация сущностей и живая матрица |
| [2026-11-29-lise-m4-novelty-pilot.md](2026-11-29-lise-m4-novelty-pilot.md) | 2026-11-29 | LISE — M4: первый false-novel на 24 claim'ах и почему он не про модель |
| [2026-11-29-lise-m4-substrate.md](2026-11-29-lise-m4-substrate.md) | 2026-11-29 | LISE — M4: temporal novelty заблокирован субстратом |
| [2026-11-29-lise-m5-falsifier.md](2026-11-29-lise-m5-falsifier.md) | 2026-11-29 | LISE — M5: фальсификатор, 3 из 3 гипотез |
| [2026-11-29-lise-m6-corpus-leap.md](2026-11-29-lise-m6-corpus-leap.md) | 2026-11-29 | LISE — M6: 50 статей и субстрат prior art, которого не было |
| [2026-11-29-lise-mimo-m4-review.md](2026-11-29-lise-mimo-m4-review.md) | 2026-11-29 | LISE — M4 review от mimo: что принято и что оспорено |
| [2026-11-29-lise-model-only-verification.md](2026-11-29-lise-model-only-verification.md) | 2026-11-29 | LISE — проверка без человека: что заменило разметку |
| [2026-11-29-lise-novelty-probe.md](2026-11-29-lise-novelty-probe.md) | 2026-11-29 | LISE — M4: судья новизны стабилен на кластере (3 claim'а × 3 варианта) |
| [2026-11-29-lise-novelty-product.md](2026-11-29-lise-novelty-product.md) | 2026-11-29 | LISE — M4: продуктовый novelty и второй заход в кластеры |
| [2026-11-29-lise-outcome-vocabulary.md](2026-11-29-lise-outcome-vocabulary.md) | 2026-11-29 | LISE — M7: закрытый словарь исходов и первый знаменатель false-novel |
| [2026-11-29-lise-overstatement-prevalence.md](2026-11-29-lise-overstatement-prevalence.md) | 2026-11-29 | LISE — насколько часто claim не следует из своей цитаты |
| [2026-11-29-lise-ranked-ab.md](2026-11-29-lise-ranked-ab.md) | 2026-11-29 | LISE — A/B ranked prior art: один novel стал known |
| [2026-11-29-lise-ranked-priors.md](2026-11-29-lise-ranked-priors.md) | 2026-11-29 | LISE — иерархический prior art: уровень вместо «есть/нет» |
| [2026-11-29-lise-reprompt.md](2026-11-29-lise-reprompt.md) | 2026-11-29 | LISE — повторный замер golden set новым промптом |
| [2026-11-29-lise-second-topic.md](2026-11-29-lise-second-topic.md) | 2026-11-29 | LISE — вторая тема: omega-3 и депрессия |
| [2026-11-29-lise-stability-pilot.md](2026-11-29-lise-stability-pilot.md) | 2026-11-29 | LISE — stability pilot: 4 открытых claim'а, 3 варианта, 1.0 |
| [2026-11-29-lise-token-accounting.md](2026-11-29-lise-token-accounting.md) | 2026-11-29 | LISE — токены за matched (P3 из аудита Cogentic) |
| [2026-11-29-lise-v8-i2a.md](2026-11-29-lise-v8-i2a.md) | 2026-11-29 | v8, инкременты I1–I2a: что изменилось и что показал замер |
| [2026-11-29-lise-v8-i2b.md](2026-11-29-lise-v8-i2b.md) | 2026-11-29 | v8, инкремент I2b: `conditional_divergence` и конец «согласия по метке» |
| [2026-11-29-lise-v8-i2c.md](2026-11-29-lise-v8-i2c.md) | 2026-11-29 | v8, инкремент I2c и приёмка: три бага, расщепление классов, оси |
| [2026-11-29-lise-v8-i3.md](2026-11-29-lise-v8-i3.md) | 2026-11-29 | v8, инкремент I3: корпусный резолвер без гипотезы |
| [2026-11-29-lise-v8-i3b.md](2026-11-29-lise-v8-i3b.md) | 2026-11-29 | v8, инкремент I3b: хвосты комбинаций, ось population, клинический класс |
| [2026-11-29-lise-v8-i4.md](2026-11-29-lise-v8-i4.md) | 2026-11-29 | v8, инкремент I4: novelty по множествам сущностей и mentions из фасетов |
| [2026-11-29-lise-ws3-accounting.md](2026-11-29-lise-ws3-accounting.md) | 2026-11-29 | LISE — WS3: честный учёт того, что модели нашли |
| [2026-11-29-lise-ws3-claim-budget.md](2026-11-29-lise-ws3-claim-budget.md) | 2026-11-29 | LISE — WS3: бюджет claim'ов и живой перезамер |
| [2026-11-29-lise-ws3-coverage.md](2026-11-29-lise-ws3-coverage.md) | 2026-11-29 | LISE — WS3: полное чтение статьи вместо бюджета 8 |
| [2026-11-29-lise-ws3-cross-model.md](2026-11-29-lise-ws3-cross-model.md) | 2026-11-29 | LISE — WS3: кросс-модельная проверка бюджета claim'ов |
| [2026-11-29-lise-ws3-lexical-index.md](2026-11-29-lise-ws3-lexical-index.md) | 2026-11-29 | LISE — WS3: лексический индекс и разметка релевантности |
| [2026-11-29-lise-ws3-prompt-variants.md](2026-11-29-lise-ws3-prompt-variants.md) | 2026-11-29 | LISE — WS3: четыре варианта промпта и предел разброса |
| [2026-11-29-lise-ws3-selection.md](2026-11-29-lise-ws3-selection.md) | 2026-11-29 | LISE — WS3: селектор под вопрос |
| [2026-11-30-lise-i7-condition-vocabulary.md](2026-11-30-lise-i7-condition-vocabulary.md) | 2026-11-30 | I7: словарь условий и нормализация имён |
| [2026-11-30-lise-i8-name-index.md](2026-11-30-lise-i8-name-index.md) | 2026-11-30 | I8: общий Trie-матчер и предвычисление множеств |
| [2026-11-30-lise-m2-deepseek-reprompt.md](2026-11-30-lise-m2-deepseek-reprompt.md) | 2026-11-30 | M2: прогон deepseek новым промптом — измерен, не переустановлен |

## Что здесь искать

- Провенанс и ingest: ws1-implementation, session-report, falsification-record;
- Извлечение и бюджет claim-ов: ws3-claim-budget, ws3-coverage, ws3-selection, ws3-prompt-variants, ws3-cross-model, ws3-accounting, m2-deepseek-reprompt, reprompt;
- Golden set и разметка: overstatement-prevalence, batch-verifier, model-only-verification, token-accounting;
- Поиск и лексикон: ws3-lexical-index, abbrev-lexicon;
- Матрица и v8: class-matrix, facet-gate, v8-i2a, v8-i2b, v8-i2c, v8-i3, v8-i3b, v8-i4;
- Новизна и prior art: m4-substrate, m4-novelty-pilot, novelty-probe, novelty-product, ranked-priors, ranked-ab, outcome-vocabulary, stability-pilot, second-topic;
- Корпуса и лицензии: corpus-expansion, m6-corpus-leap, i6-license-feasibility, i6-open-corpus, m5-falsifier, investigate;
- Аудиты и ревью: cogentic-audit, gemini-project-review, contradiction-unit-review, ideation-scout.
