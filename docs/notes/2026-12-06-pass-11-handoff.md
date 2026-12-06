# Передача Захода 11 следующему агенту (11.A закрыт, 11.B–11.E не начаты)

**Дата:** 2026-12-06.
**Состояние:** 11.A закрыт; ветка `main` впереди `origin/main` на 107 коммитов; рабочее дерево чистое.
**План:** [2026-12-06-pass-11-local-first-product.md](../../plans/2026-12-06-pass-11-local-first-product.md).
**Роадмап:** [PLATFORM_ROADMAP.md](../../plans/PLATFORM_ROADMAP.md) — §1 строка 11, §5 «Заход 11», §6.12 (решения 1–14), §7 (журнал).
**Отчёт 11.A:** [2026-12-06-z11-extract-v3.md](../reports/2026-12-06-z11-extract-v3.md).

---

## 1. Что сделано (11.A) и чем это подтверждено

| commit | что |
|---|---|
| `253ddd7` | merge ветки `pass11a` |
| `c5c5668` | нормализация плоских фасетов, раздельные счётчики, replay-гейт, `attach_run_entities` + `extract_mentions`, офлайн-фикстуры, фикс §3.3/§5 отчёта Захода 7 |
| `07b6d7e` | непрошенные `contexts` в ответе не стирают статью (drop + audit) |
| `a66aa3d` | форматирование |
| `e0bad96` | честная семантика счётчиков: `claims_rejected` vs `flat_shape_claims`, причины только по фактическим отказам |
| `60c19df` | сетевой таймаут LLM ретраится как 5xx |
| `155cc7e` | живой Контур Б v3, квитанции `bench/platform/receipts/2026-12-06-z11-extract-v3/`, отчёт v3 |
| `485a3d6` | `LlmCache` потокобезопасен |
| `2ba1951` | правки по глубокому ревью mimo (см. §2) |
| `c74ed39` | дельта-ревью: тест алиасов одного CURIE, `rejected` в живой сводке, зелёный ruff |

**Ворота на финальном дереве (`2ba1951`):**
`ruff check` / `ruff format --check` — чисто; `mypy src` + 5 пакетов — Success;
**pytest workspace — 1799 passed**; `bench/audit` — 31 passed;
`--offline-verify` — ok; `--replay-receipts --assert-baseline` — ok;
`tsc --noEmit` — ok.

**Ключевые числа:**
- matched-pair на 40 ответах Захода 7: **445 → 599 принятых (+154, +34.6 %)**; `claims_rejected=47`, `arms_refused=5`, `refused_arm_claim_refs=10`, `normalized_facets=154`, `flat_shape_claims=167`; причины `{comparator:16, context-facet:1, long:10, quote:10, arm:10}` = 47.
- живой Контур Б v3 (5×8, deepseek-v4.1-flash): `claims` **125 [112..129]** (v2 было 95 [47..115]), `failed 0 [0..0]`, `normalized_facets` 47 [0..62]; квитанции коммичены.
- Сущности: на свежей БД без ручного seed рой создаёт `EntityNode` из matched-фасетов и рёбра `mentions`; `GET /api/runs/{id}/bio` отдаёт CURIE и facts (тест `packages/lise-web/tests/test_serve_entities.py`).

## 2. Глубокое ревью 11.A (mimo max) и как закрыто

Ревью на замороженном снапшоте `155cc7e`: 6/6 заявлений подтверждены, независимый пересчёт чисел совпал, доверие **8/10**. Найдено и закрыто в `2ba1951`:

- **MAJOR:** незнакомый верхний ключ ответа бросал `ValidationError` и ронял весь прогон/replay. Теперь всё вне запрошенной формы идёт в `dropped_response_keys` + аудит, claim'ы статьи сохраняются; тесты «чужой ключ не фатален» и «плоская форма считается даже при отказе».
- **MINOR:** `entities` считается по дельте `corpus.count(kind="entity")` — алиасы одного CURIE не завышают счётчик.
- **MINOR:** `flat_shape_claims` теперь буквально «все плоские claim'ы» (включая отклонённые по unknown key).
- **MINOR:** `flat_shape_claims` добавлен в metrics живой сводки; `summary.json` перегенерирован.
- **MINOR:** контракт выровнен (`dropped_response_keys` — у `HarvestReport`, не у `ExtractBatch`).
- **A7:** подсказка в промпт «цитируй рукав дословно» **не добавлялась** (меняет `PROMPT_VERSION`, нужен отдельный Контур Б). Работают счётчик `refused_arm_claim_refs` и аудит; решение записано в плане (A7), отчёте v3 §5 и §6.12.
- **Ворота 11.A п.3** закрыты интеграционным тестом `test_serve_entities.py` (свежая БД, без seed).
- Дополнительно: живые прогоны вскрыли и закрыли два бага — таймаут LLM терял статью, `LlmCache` падал в threadpool.

**Дельта-ревью (2ba1951) — 8/10, 11.A можно закрывать.** MAJOR закрыт по существу (drop+audit+revert-чувствительный тест+replay); M1/M3/M4 закрыты, M2 закреплён тестом алиасов одного CURIE, ворота 11.A п.3 закрыты интеграционным тестом. Открытые долги (не блокеры, в 11.B): (a) `claims`/`contexts` не-списком всё ещё фатальны — остаток класса MAJOR; (b) `summary.json` генерируется ad-hoc (метрика `rejected` вернулась, но генератор живёт в `summarize_live_receipts`; следующий шаг — писать сводку из него в `live_run`).

## 3. Живой пилот (данные вне git)

Слепой прогон на `human_sr_v1` (PLOS ONE 2016, кетогенная диета у мышей; текст обзора исключён из корпуса):
7/7 исследований покрыты claim'ами (9–20 на статью), 106 claim'ов, 26 контекстов; доминирующее направление по опухоли — `decrease` (совпадает с выводом обзора); 58 claim'ов про опухоли мозга с разбросом направлений (decrease 17, increase 14, no_effect 22, mixed 4); 2 конфликтные пары `conditional_divergence`.
Артефакты: `bench/pilot/human_sr_live.py`, отчёт `data/pilot/human_sr_report.json`.

## 4. Реальный lake (на момент передачи)

- `data/pilot/lake.db` — Europe PMC, CC BY, онкология 2012–2026, сортировка по цитированиям. **Сборка завершена: ровно 300 000 работ**, 299 001 с абстрактом, 299 564 с DOI, 291 305 с PMCID; 923 МБ; 300 страниц за 7 700 с, память не росла. Поиск: `LakeRetriever.search(..., limit=40)` — 0.22 с на вопросе про кетогенную диету, 0.37 с на метформине; топы релевантны.
- **Важное ограничение lake:** `is_retracted = 0` у всех 300k, потому что сборщик не разобрал флаги ретракций Europe PMC. Значит материализатор не увидит отозванные статьи из этого озера, и защита «retracted не цитируется» на нём не работает. Перед реальными прогонами — либо дополнить `build_lake.py` разбором `commentCorrectionList`/типа публикации, либо прогонять retraction-check на уровне корпуса. В пилоте `human_sr_v1` ретракций нет, поэтому числа пилота это не затрагивает.
- Сборщик: `bench/pilot/build_lake.py`, курсор в `data/pilot/lake.db.cursor.json`, сборка возобновляемая.
  ```bash
  .venv/bin/python -m bench.pilot.build_lake --db data/pilot/lake.db --max-records 300000 \
    --page-size 1000 --sort 'CITED desc' \
    --query '(TITLE_ABS:cancer OR TITLE_ABS:tumor OR TITLE_ABS:tumour OR TITLE_ABS:oncology OR TITLE_ABS:neoplasm) AND SRC:MED AND PUB_YEAR:[2012 TO 2026] AND LICENSE:"cc by"'
  ```
- Проверено: `LakeRetriever(lake).search(question)` на трёх вопросах выдаёт релевантные статьи, включая мета-обзор метформина (PMC5178140).

## 5. Что делать дальше (строго по плану)

### 11.B — память, отмена, экспорт, `zoom_status`, живой счётчик токенов (4 дня)

Файлы: `packages/lise-web/src/lise_web/{runs.py,app.py,views.py,services.py}`, `frontend/src/hooks/useRun.ts`, `tabs/PrismaTab.tsx`, `components/RunRail.tsx`, тесты.

Контракты:
- `RunRegistry.hydrate(limit=200)` при старте из `corpus_runs` (+ `run_selection_log`); результат — ленивый `swarm.replay(run_id)`; `GET /api/runs` и `GET /api/runs/{id}` работают после рестарта.
- `DELETE /api/runs/{run_id}`: отмена задачи и зума, `status="cancelled"`, spend сохраняется; «Стоп» в UI вызывает API.
- `GET /api/runs/{id}/bibtex|pack` по пулу рана без `topicId`; тема создаётся on demand.
- `zoom_status: idle|running|failed` в summary; фронт опрашивает статус, ошибка видна, stale-матрица не выдаётся за новую.
- **Цены и ETA нет** (требование пользователя): `SwarmEvent("usage")` с накопленными `prompt_tokens/completion_tokens/extractor_calls`, `spend_live` в summary и SSE-кадр `usage`, счётчик в UI.
- Таксономия ошибок (`missing_key`, `rate_limited`, `upstream_timeout`, `empty_pool`, `no_fulltext`) + deep-health.

Ворота: restart-тест; `bibtex/pack` из `serve`; отмена ≤2 с и 0 новых вызовов; зум success/fail; `spend_live` монотонен и совпадает с финальным `spend`.

### 11.C — доставка и данные (8 дней)
Dockerfile/compose/healthcheck; `lise setup` + `~/.config/lise/config.toml` + `/api/settings`; `lise pack build|fetch`; три стартовых пака; визард; PyPI как вторичный путь. Ворота — §11.C плана.

### 11.D — научная поверхность (9 дней)
`lise ingest-pdf` (GROBID/Docling) и BibTeX; экран «Ответ» (детерминированный Markdown + цитаты); поиск FTS5; i18n `ru/en`; фоновые запуски и уведомления **только внутри lise**.

### 11.E — доверие и релиз (6 дней + пилот)
Feedback по claim'ам (schema v9), live-smoke/docker/e2e в CI, USER_GUIDE/TROUBLESHOOTING, релиз `v0.20.0`, пилот 3–5 учёных по DoD §4 плана.

## 6. Как работать (обязательно)

- **Рабочие (hy4-flash max):** `subagent(provider="polza", model="tencent/hy4-flash@provider=tencent/fp8", reasoning_effort="max")`, в отдельном `git worktree` (`git worktree add -b pass11b ../lise-wt/pass11b HEAD`, затем `UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev`). Точный список файлов/контрактов/ворот; проверять дифф и тесты самому.
- **Глубокое ревью (mimo max):** `provider="polza", model="xiaomi/mimo-v2.6-pro@provider=xiaomi/fp8", reasoning_effort="max"` на **замороженном** worktree (`git worktree add --detach ../lise-wt/review-11b <sha>`), дожидаться конца, не менять дерево под ревью.
- **Живые прогоны:** ключ из `~/.dsh/.credentials.yaml` (`refs.POLZA_API_KEY`) не печатая; base `https://polza.ai/api/v1`; модель `deepseek/deepseek-v4.1-flash-1017@provider=alibaba`. Секреты не коммитить/логировать.
- **Ворота после этапа:** ruff/format, mypy src+5 пакетов, pytest workspace, bench/audit, `--offline-verify`, `--replay-receipts --assert-baseline`, фронтенд `tsc/build/contrast/e2e` (для 11.B+).
- **Правила:** провенанс не ослаблять (никаких `context_id=None` на отбракованный рукав, сущности только matched); `src/lise` — stdlib-only; миграции идемпотентны; conventional commits по-английски; числа в отчётах/§1/§7 — тем же коммитом.
- **Не забыть:** `git status` чистый; квитанции живых прогонов коммитить; `summary.json` — формат 2.

## 7. Открытые вопросы

1. Lake: 300k готов, но ретракции в нём не размечены (см. §4) — это первое, что стоит починить перед live-прогонами на озере.
2. Второй human-ground-truth кейс (мета-обзор метформина PMC5178140) или достаточно `human_sr_v1` + lake.
3. Состав стартовых паков для 11.C (из этого oncology-lake, CC BY) и лицензии.
4. Пилот 11.E: кто из учёных, домен, метрики (TTFI, доля непустых, «я этого не знал»).

---

**Если файл разошёлся с кодом — верь коду и §7 роадмапа, расхождение запиши в §6.12.**
