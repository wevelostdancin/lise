# Передача Захода 11 следующему агенту (после закрытия 11.A)

**Дата:** 2026-12-06.
**Состояние:** 11.A закрыт и слит в `main`; 11.B–11.E не начаты.
**План:** [../../plans/2026-12-06-pass-11-local-first-product.md](../../plans/2026-12-06-pass-11-local-first-product.md).
**Роадмап:** [../../plans/PLATFORM_ROADMAP.md](../../plans/PLATFORM_ROADMAP.md) (§1 строка 11, §5 «Заход 11», §6.12 решения, §7 журнал).

---

## 1. Что уже сделано (11.A)

Коммиты в `main` (в порядке слияния):

| commit | что |
|---|---|
| `253ddd7` | merge ветки `pass11a` |
| `c5c5668` | нормализация плоских фасетов, раздельные счётчики, replay-гейт, `attach_run_entities` + `extract_mentions`, офлайн-фикстуры, фикс §3.3/§5 отчёта Захода 7 |
| `07b6d7e` | непрошенные `contexts` в ответе не стирают статью (drop + audit) |
| `a66aa3d` | форматирование |
| `e0bad96` | честная семантика счётчиков: `claims_rejected` vs `flat_shape_claims`, причины только по фактическим отказам |
| `60c19df` | сетевой таймаут LLM ретраится как 5xx |
| `155cc7e` | живой Контур Б v3 + отчёт `docs/reports/2026-12-06-z11-extract-v3.md` + квитанции |
| `485a3d6` | `LlmCache` потокобезопасен (lock) |

Результаты:

- **Workspace: 1794 passed**; `bench/audit`: 31 passed; ruff/format/mypy чисто; `--offline-verify` ok.
- **Replay-гейт:** 40 ответов Захода 7 новым компилятором — **445 → 599 принятых (+154, +34.6 %)**; `claims_rejected=47`, `arms_refused=5`, `normalized_facets=154`, `flat_shape_claims=167`; причины `{comparator:16, context-facet:1, long:10, quote:10, arm:10}` = 47.
- **Живой Контур Б v3:** `claims` **125 [112..129]** (v2 было 95 [47..115]), `failed 0 [0..0]`, `normalized_facets` 47 [0..62]; квитанции в `bench/platform/receipts/2026-12-06-z11-extract-v3/`.
- **Сущности:** на свежей БД рой создаёт `EntityNode` из matched-фасетов и рёбра `mentions`; ambiguous/unmatched не создают узлов; повторный прогон идемпотентен (тесты `packages/lise-swarm/tests/test_run_entities.py`).
- **Два живых бага найдены и закрыты:** таймаут провайдера терял статью; `LlmCache` падал в threadpool.

Открытые/известные ограничения 11.A:

- нормализация не чинит отказы по `quote not found`, длине фасета, `comparator` внутри `facets` и чужим рукавам — это честный остаток (47 на старых ответах);
- `rejected_reasons` в живых квитанциях считаются на момент прогона; в `summary.json` они пересчитаны финальным классификатором (в отчёте описано);
- `ground_corpus(run_id=...)` фильтрует по claim'ам рана через `corpus_links.run_id`; тест есть, но на больших корпусах не мерялся;
- отчёт Захода 7 (`2026-12-06-z7-extract-v2-contour-b.md`) исправлен только в §3.3/§5; остальные числа — исторические.

## 2. Живой пилот (уже прогнан, данные вне git)

Слепой прогон на `human_sr_v1` (PLOS ONE 2016, кетогенная диета у мышей; текст обзора исключён из корпуса):

- 7/7 исследований покрыты claim'ами (9–20 на статью), 106 claim'ов, 26 контекстов;
- доминирующее направление по опухоли — `decrease` (совпадает с выводом обзора);
- 58 claim'ов про опухоли мозга с разбросом направлений (decrease 17, increase 14, no_effect 22, mixed 4) — гетерогенность подгруппы видна;
- 2 конфликтные пары `conditional_divergence`.
- Артефакты: `bench/pilot/human_sr_live.py`, отчёт `data/pilot/human_sr_report.json`.

## 3. Реальный lake (в процессе на момент передачи)

- `data/pilot/lake.db` — Europe PMC, CC BY, онкология 2012–2026, сортировка по цитированиям, цель **300 000** работ; на момент передачи ~220 000, ~630 МБ, память не растёт.
- Сборщик: `bench/pilot/build_lake.py` (курсор сохраняется в `data/pilot/lake.db.cursor.json`, сборка возобновляемая).
- Продолжить/возобновить:
  ```bash
  .venv/bin/python -m bench.pilot.build_lake --db data/pilot/lake.db --max-records 300000 \
    --page-size 1000 --sort 'CITED desc' \
    --query '(TITLE_ABS:cancer OR TITLE_ABS:tumor OR TITLE_ABS:tumour OR TITLE_ABS:oncology OR TITLE_ABS:neoplasm) AND SRC:MED AND PUB_YEAR:[2012 TO 2026] AND LICENSE:"cc by"'
  ```
- Проверка поиска (без LLM): `LakeRetriever(lake).search(question, limit=40)` — на трёх вопросах выдаёт релевантные статьи, включая сам мета-обзор метформина.

## 4. Что делать дальше (строго по плану)

### 11.B — память, отмена, экспорт, `zoom_status`, живой счётчик токенов (4 дня)

Файлы: `packages/lise-web/src/lise_web/{runs.py,app.py,views.py,services.py}`, фронтенд `hooks/useRun.ts`, `tabs/PrismaTab.tsx`, `RunRail`, тесты.

Контракты:
- `RunRegistry.hydrate(limit=200)` при старте: читает `corpus_runs` + `run_selection_log`, строит `RunRecord`; результат — ленивый `swarm.replay(run_id)`; `GET /api/runs` и `GET /api/runs/{id}` работают после рестарта.
- `DELETE /api/runs/{run_id}`: отмена задачи и зума, `status="cancelled"`, spend сохраняется; «Стоп» в UI вызывает API.
- `GET /api/runs/{id}/bibtex|pack` по пулу рана без `topicId`; тема создаётся on demand.
- `zoom_status: idle|running|failed` в summary; фронт опрашивает статус, ошибка видна, stale-матрица не выдаётся за новую.
- **Цены и ETA нет** (требование пользователя): `SwarmEvent("usage")` с накопленными `prompt_tokens/completion_tokens/extractor_calls`, `spend_live` в summary и SSE-кадр `usage`, счётчик в UI.
- Таксономия ошибок (`missing_key`, `rate_limited`, `upstream_timeout`, `empty_pool`, `no_fulltext`) + deep-health.

Ворота: restart-тест; `bibtex/pack` из `serve`; отмена ≤2 с и 0 новых вызовов; зум success/fail; `spend_live` монотонен и совпадает с финальным `spend`.

### 11.C — доставка и данные (8 дней)

Dockerfile/compose/healthcheck; `lise setup` + `~/.config/lise/config.toml` + `/api/settings`; `lise pack build|fetch`; три стартовых пака; визард; PyPI как вторичный путь. Ворота — в плане §11.C.

### 11.D — научная поверхность (9 дней)

`lise ingest-pdf` (GROBID/Docling) и BibTeX; экран «Ответ» (детерминированный, Markdown + цитаты); поиск FTS5; i18n `ru/en`; фоновые запуски и уведомления **только внутри lise** (без OS/третьих приложений).

### 11.E — доверие и релиз (6 дней + пилот)

Feedback по claim'ам (schema v9), live-smoke/docker/e2e в CI, USER_GUIDE/TROUBLESHOOTING, релиз `v0.20.0`, пилот 3–5 учёных по DoD §4 плана.

## 5. Как работать (обязательно)

- **Рабочие (hy4-flash max)** — через `subagent` с `provider=polza`, `model=tencent/hy4-flash@provider=tencent/fp8`, `reasoning_effort=max`, в отдельном `git worktree` (`git worktree add -b pass11b ../lise-wt/pass11b HEAD`, затем `UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev`). Давать точный список файлов, контрактов, задач и ворот; проверять дифф и тесты самому.
- **Глубокое ревью (mimo max)** — `provider=polza`, `model=xiaomi/mimo-v2.6-pro@provider=xiaomi/fp8`, `reasoning_effort=max`, на **замороженном** worktree (`git worktree add --detach ../lise-wt/review-11b <sha>`), чтобы ревьюер не видел новых файлов и не перепроверял себя. Дожидаться окончания перед следующим этапом.
- **Живые прогоны** — ключ брать из `~/.dsh/.credentials.yaml` (refs.POLZA_API_KEY) **не печатая**, база `https://polza.ai/api/v1`, модель `deepseek/deepseek-v4.1-flash-1017@provider=alibaba`. Секреты не коммитить и не логировать.
- **Ворота после каждого этапа:** `ruff check/format`, `mypy src` + 5 пакетов, `pytest` workspace, `bench/audit`, `--offline-verify`, `--replay-receipts --assert-baseline`, фронтенд `tsc/build/contrast/e2e` (для 11.B+).
- **Правила:** провенанс не ослаблять (никаких `context_id=None` на отбракованный рукав, сущности только matched); ядро `src/lise` — stdlib-only; миграции идемпотентны; коммиты conventional, английский.
- **Не забыть:** `git status` должен быть чистым перед сдачей; числа в отчётах и §1/§7 роадмапа — тем же коммитом.

## 6. Открытые вопросы к следующему агенту

1. Оставить ли lake-сборку на 300k или остановить на 220k (память/диск: сейчас ~630 МБ, диск свободен ~90 ГБ).
2. Нужен ли второй human-ground-truth кейс (мета-обзор метформина PMC5178140) или достаточно `human_sr_v1` + реального lake.
3. 11.C паки: строить из этого же oncology-lake (CC BY) — согласовать состав и лицензии.
4. После 11.E — пилот: кто из учёных, какой домен, какие метрики (TTFI, доля непустых, «я этого не знал»).

---

**Если что-то в этом файле разошлось с кодом — верь коду и §7 роадмапа, а расхождение запиши в §6.12.**
