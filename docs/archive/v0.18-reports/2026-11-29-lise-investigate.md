# LISE — отчёт по гипотезе: три гипотезы, 100 % цитат

**Сессия:** 29.11.2026. Инкремент M6 «отчёт-бандл»: `lise investigate` собирает
матрицу, фальсификатора и citecheck в один Markdown-отчёт с `citation_token`.
Отчёт ничего не пишет и не вызывает модель — он компонует то, что уже посчитано.

---

## 1. Что сделано

| часть | что | где |
|---|---|---|
| сборка | `investigate`: evidence, матрица, противоречия, границы, фальсификация, цитаты | [src/lise/report.py](../../src/lise/report.py) |
| рендер | `render_markdown`: заголовок, статус, противоречия с токенами, примеры границ, контрпример/граница/тест, citecheck | там же |
| дверь | `lise investigate --db ... --hypothesis ... [--falsification f.json] [--out report.md] [--json]`; код 1, если citecheck не прошёл | [src/lise/cli.py](../../src/lise/cli.py) |
| вход | блок фальсификации — ровно вывод `lise falsify` (валидируется), блок цитат — `lise.check` | [src/lise/falsify.py](../../src/lise/falsify.py) |

Отчёт **не вызывает модель**: без фальсификации он так и пишет — «run
`lise falsify` and pass its JSON here». Так число в отчёте нельзя поднять
лишним вызовом.

## 2. Замер

| гипотеза | claim'ов | статей | противоречий | границ | контрпримеров | citecheck |
|---|---:|---:|---:|---:|---:|---|
| кетодиета и опухоли | 50 | 3 | 0 | 63 | 3 | ок |
| пробиотик и PsA | 16 | 1 | 0 | 0 | 1 | ок |
| мирицетин и HDL | 16 | 1 | **2** | 0 | 1 | ок |

**82 цитаты, 82 прошли проверку по артефактам (100 %).** Отчёты —
[bench/m6/reports/](../../bench/m6/reports/): `keto.md`, `probiotic.md`,
`myricetin.md`.

Пример из мирицетинового отчёта: противоречие «Myricetin doses below 100 mg/kg
significantly reduced HDL-cholesterol» (`c7269f09a8862`, refutes) против
«Excluding the first arm of the Nallappan et al. (2023) study led to a
significant improvement in HDL-cholesterol levels» (`c430331d2683c`, supports),
причина — `direction decrease vs increase`. Это ровно та пара, которую матрица
нашла в M3; отчёт её только показывает.

## 3. Честность замера

- **фальсификация не пересчитывалась**: в отчёт передан JSON прошлого прогона
  M5 (субагент, hy4-flash, reasoning max); `investigate` его валидирует и
  рендерит, а не генерирует заново;
- **citecheck шёл с артефактами** (`--artifacts`): каждая цитата читается по
  своим смещениям в тексте статьи, а не только «ссылка резолвится»;
- **новизны в отчёте нет** и это не забыто: M4 `blocked (substrate)`, блока
  novelty в отчёте нет вовсе, чтобы не показывать пустой раздел;
- **корпус — 10 статей.** M6 требует 50+; отчёт-бандл готов, веха ждёт данных.

## 4. Что это меняет

Три механизма (матрица, фальсификатор, citecheck) впервые соединены в один
читаемый артефакт: гипотеза → доказательства → противоречия → граница →
контрпример → решающий тест → проверенные цитаты. Это то, что M6 называет
production v1; не хватает только объёма корпуса.

## 5. Проверки

```bash
.venv/bin/ruff check src tests                     # All checks passed
.venv/bin/ruff format --check src tests            # 92 files formatted
.venv/bin/mypy src                                 # 47 files, no issues
.venv/bin/python -m pytest tests/ -q               # 1137 passed
.venv/bin/lise investigate --db /tmp/lise-real/relevance.db \
  --hypothesis a95e1a1189db4911a537684e99ada4fd \
  --falsification bench/m6/live/0.falsification.json \
  --artifacts /tmp/lise-real/relevance.db.artifacts --out bench/m6/reports/keto.md  # exit 0
```

## 6. Где смотреть

- [src/lise/report.py](../../src/lise/report.py) — сборка и Markdown;
- [CONTRACT.md](../../CONTRACT.md) — раздел `lise.report`;
- [bench/m6/reports/](../../bench/m6/reports/) — три отчёта;
- [отчёт M5](2026-11-29-lise-m5-falsifier.md) — откуда взялись контрпримеры.
