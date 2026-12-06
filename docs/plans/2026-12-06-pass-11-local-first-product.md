# Заход 11 — локальный first продукт: честное извлечение, память, доставка и экран ответа

**Статус:** 11.A, 11.B, 11.C, 11.D, 11.E (кроме пилота E5) и 11.F закрыты; открыт только пилот на учёных.
**Дата:** 2026-12-06.
**Предусловия:** Заходы 0–10 закрыты; на дереве `1775 passed` + `31 passed` в `bench/audit`; `ruff`/`format`/`mypy` чисто; `live_extract_v2.py --offline-verify` — ok; `main` впереди `origin/main` на 94 коммита.
**Решение о развилке:** **локальный first**. Хостинг, аккаунты и multi-user в этот заход не входят (см. §8). Продукт ставится на машину учёного (Docker — основной путь), данные и ключи остаются у него, сеть — только к провайдеру модели и к открытым БД по явному запросу.
**Источники:** read-only верификация Заходов 7–10, независимые ревью `hy4-flash (max)` и `mimo-v2.6-pro (max)`, продуктовый разбор last mile. Числа ниже воспроизведены всеми тремя сторонами; расхождения сведены в §7.

---

## 0. Резюме

Продукт уже умеет главное и редкое: провенанс, PRISMA, replay, pack, лицензионные гейты. Он не умеет **быть продуктом**: его нельзя поставить без терминала, он не приносит данных из коробки, не принимает PDF, теряет историю при рестарте, не отдаёт экспорт в `serve`, не умеет отменять запуск, не показывает расход токенов в реальном времени и не отвечает на вопрос — только показывает матрицу.

Заход 11 закрывает это шестью стадиями. Каждая стадия — отдельная серия коммитов с собственными воротами; заход считается закрытым только когда выполнены **и** ворота стадий, **и** продуктовый Definition of Done (§4), **и** пилот на 3–5 учёных (§11.E).

| стадия | тема | дней | критический путь |
|---|---|---|---|
| **11.A** | Честность извлечения: фасеты, счётчики, сущности, квитанции | 4 | да |
| **11.B** | Память, отмена, экспорт, статусы | 4 | да |
| **11.C** | Доставка и данные: Docker, setup, packs, визард | 8 | да |
| **11.D** | Научная поверхность: PDF, ответ, поиск, i18n, фон | 9 | после A |
| **11.F** | Инженерный CI, инфобезопасность и open-source поверхность | 3 | параллельно C/D |
| **11.E** | Доверие и релиз: feedback, live CI, docs, пилот | 6 + пилот | после C и F |

Итого ≈ 31 рабочий день; 11.B и 11.D можно вести параллельно после 11.A.

---

## 1. Известные дефекты, которые обязан закрыть заход

Каждый пункт — с доказательством и измеренным числом. Это не «идеи», а долг.

| # | дефект | доказательство | число |
|---|---|---|---|
| D1 | Плоские фасеты в ответе модели отвергают валидные claim'ы | `_compile_claim` → `unknown claim key(s)`; 167 из 201 отказа | +154 claim'а (+34.6%), 445→599 при свёртке |
| D2 | Счётчик `rejected` смешивает отказы claim'ов и рукавов | `live_extract_v2.py:250` `rejected + len(refused_arms)`; `harvesting.py:116` то же в продукте | 72 claim'а + 1 рукав = «73» в отчёте; отчёт прочитал это как claim'ы |
| D3 | Нет гейта-реплея квитанций | `tests/test_bench_manifest.py` проверяет только `build_scorecard --check` | ни один тест не перечитывает `raw_json` компилятором |
| D4 | Offline-гейт слеп к реальным режимам отказа | `_synth_answer` всегда даёт вложенные `facets` и цитирует первую строку промпта | 167+17+7 отказов недостижимы в гейте |
| D5 | Рой не создаёт `EntityNode`/`mentions` | `grep attach_entity\|extract_mentions packages/lise-swarm/src` → 0; `ExtractBatch.entities=()` | свежая БД: paper 1, claim 1, entity 0, mentions 0; BioDB пуст |
| D6 | `ground_corpus` принимает `run_id`, но не использует | `grounder.py:170-174` | run-scoped граундинг не реализован |
| D7 | Сущности из ответа модели молча выбрасываются | `harvesting.py:94` `json.dumps({"claims": ...})` | ни отказа, ни счётчика, ни аудита |
| D8 | Сальваж рукава — ослабление провенанса | `extractor.py:642-644`; оба ревьюера | +1 сейчас, +6 после D1; **отклонено** (§7.2) |
| D9 | Отчёт Захода 7 объясняет run 2 неверно | `docs/reports/2026-12-06-z7-extract-v2-contour-b.md` §3.3 и §5 | 70 из 72 — плоские фасеты, 0 — рукав |
| D10 | История запусков живёт в памяти | `RunRegistry.__init__` → пустой dict; манифесты в `corpus_runs` | после рестарта список пуст, старый run не открывается |
| D11 | Экспорт в `serve` недостижим | `PrismaTab` требует `topicId`; `serve` создаёт run с `topic_id=None` | BibTeX/pack не появляются никогда |
| D12 | Нет отмены запуска и живого счётчика токенов | нет `DELETE /runs/{id}`; `stop()` только рвёт SSE; `spend` виден только после завершения | сервер продолжает жечь токены; расхода в реальном времени нет |
| D13 | Зум: 14 с, нет статуса, глотает ошибки | `useRun.ts:223-233`; `summary()` без `zoom_status` | при `null`-ответах диспатча нет вообще |
| D14 | Нет двери для PDF/Zotero | `ingest --file` читает UTF-8; `PdfExternalAdapter` без CLI/UI | учёный не может принести свою библиотеку |
| D15 | Нет ответа на вопрос | вкладки Matrix/Bio/Falsifier/PRISMA; `lise investigate` только CLI | нет экрана «что известно» |
| D16 | Нет поиска по корпусу | в API только excerpt по `paper_id` | первый рефлекс учёного не обслуживается |
| D17 | Нет доставки и данных | `git clone` + `uv sync`; Dockerfile нет; 94 коммита локально | первый запуск невозможен без терминала и озера |
| D18 | Нет онбординга, i18n и внятных ошибок | один help-текст; `lang="ru"`; `internal_error` | «без обучения» не выполняется |
| D19 | Нет обратной связи, живого CI и пилота | нет endpoint'а feedback; все фейки каноничны | продукт не учится на ошибках |

---

## 2. Принципы захода (нарушение = отказ ревью)

1. **Провенанс не ослабляется.** Никаких `context_id` на непроверенные условия, никаких сущностей из несматченных имён, никаких claim'ов без проверенной цитаты. Нормализация фасетов — это сериализация, не доказательство.
2. **Каждый сальваж считается.** Любое расширение принятой схемы (`flat_facets_salvaged`, `dropped_response_keys`) обязано попасть в квитанцию, манифест и UI-счётчик. Тихая толерантность запрещена.
3. **Детерминированный ответ.** Первая версия экрана «Ответ» строится шаблоном из proofs/matrix/prisma/falsification, без LLM-синтеза. Каждое предложение прослеживается к claim'у или числу.
4. **Local-first.** Loopback, данные в `/data`, ключ у пользователя, телеметрии нет. Сеть — только провайдер модели и явные запросы к открытым БД.
5. **Контур А без сети.** Любая новая дверь (PDF, pack, wizard) имеет офлайн-фикстуру и тест.
6. **Один заход — пять стадий.** Каждая стадия — отдельный коммит(ы) и PR; заход закрывается только продуктовым DoD.
7. **Ядро остаётся stdlib-only**, DAG пакетов не ломается.
8. **Совместимость БД.** Новые таблицы — `SCHEMA_VERSION = 9`, миграция идемпотентна, старые БД открываются.
9. **Английский — второй язык, не замена.** UI-строки выносятся в словари; `ru` остаётся дефолтом до пилота.
10. **Никаких «потом» в диффе.** Всё, что не входит, записывается в §8 одной строкой.

---

## 3. Стадии

### 11.A. Честность извлечения (4 дня)

**Цель.** Перестать терять валидные claim'ы из-за формы ответа, перестать смешивать типы отказов, зажечь сущности и `mentions` на свежей БД, сделать квитанции пересчитываемыми и научить гейт видеть реальные режимы отказа.

**Объём и файлы.**
- `src/lise/extractor.py` — нормализация формы, счётчики, `GroundingResult.entity_type`.
- `src/lise/models.py` — `GroundingResult`/`HarvestReport`-совместимые поля (аддитивно).
- `packages/lise-swarm/src/lise_swarm/{harvesting.py,harvester_abstract.py,harvester_fulltext.py,engine.py}` — раздельные счётчики, шаг сущностей.
- `packages/lise-swarm/src/lise_swarm/grounding.py` — новый модуль `attach_run_entities`.
- `packages/lise-ontology/src/lise_ontology/grounder.py` — run-scoped выборка.
- `bench/platform/live_extract_v2.py` — `--replay-receipts`, новые фикстуры формы, раздельные счётчики.
- `packages/lise-web/tests/test_serve_cli.py` — тест без ручного seed.
- `docs/reports/2026-12-06-z7-extract-v2-contour-b.md` — исправление §3.3/§5.

**Контракты.**
- `compile_extract_batch` принимает claim с плоскими `FACET_KEYS` **только если** ключа `facets` нет; создаёт `facets` до `_compile_claim`; возвращает `ExtractBatch.normalized_facets: int`.
- Политика коллизий: `facets` + плоские ключи → вложенные побеждают; если значения расходятся — `RejectedClaim("facet value conflict")`. Плоские + не-FACET ключи → отказ как раньше.
- `HarvestReport`: `claims_rejected`, `arms_refused`, `normalized_facets`, `dropped_response_keys`. `SpendSummary.rejected_claims` — только claim'ы; `refused_arms` отдельно.
- `ResearchSwarm.run` после `Wave 2` (до `_analyse`): `attach_run_entities(store, grounder, run_id=..., paper_ids=pool, session_id=..., committer=...)` → сматченные фасетные значения становятся `EntityNode` c `curie`, затем `extract_mentions(MentionScope(paper_ids=pool), run_id=run_id)`.
- Только `status == "matched"`; `ambiguous` и `unmatched` не создают узлов и попадают в счётчик `entities_skipped`.
- `ResearchResult`/манифест: `entities`, `mentions`, `entities_skipped`; SSE-кадр `wave_2_deep_delta` получает эти счётчики.

**Задачи.**
- [ ] A1. Разделить счётчики отказов в `live_extract_v2` и `HarvestReport`; инвариант-тест: `claims_rejected + arms_refused == старый rejected`, сумма `rejected_reasons` равна `claims_rejected`; обновить `summary.json` форматом `lise.extract-v2.summary/2` (старый сохранить как `summary-v1.json`).
- [ ] A2. Нормализация плоских фасетов до `_compile_claim`; `normalized_facets` в batch/receipts/manifest; тесты: плоский ответ принят; `mood` отвергнут; `comparator` внутри `facets` отвергнут; конфликт значений отвергнут; >200 символов отвергнут; парафраз цитаты отвергнут.
- [ ] A3. `--replay-receipts`: перечитать 5 закоммиченных квитанций, пересчитать accepted/rejected/reasons, сравнить с `summary`; режим становится тестом `tests/test_receipts_replay.py` и гейтом CI (без сети). Причины считаются только по фактическим отказам; форма ответа — отдельный счётчик `flat_shape_claims`.
- [ ] A4. Новые фикстуры офлайн-гейта: плоский ответ, парафраз цитаты, `comparator` в фасетах, значение >200, неизвестный рукав — каждая с ожидаемым исходом; `_synth_answer` больше не цитирует первую строку промпта как единственный сценарий.
- [ ] A5. Сущности: `GroundingResult.entity_type` (аддитивно), `attach_run_entities`, run-scoped `ground_corpus(run_id=...)`, `extract_mentions` по пулу через committer; идемпотентность (второй прогон = 0 новых); счётчик `entities` — по дельте числа узлов, чтобы алиасы одного CURIE не завышали его.
- [ ] A6. `claims_from_response`: верхние ключи вне запрошенной формы (`entities`, `mentions`, `contexts` без запроса и любые незнакомые ключи провайдера) → `dropped_response_keys` + запись аудита, без записи и без падения волны; тесты «чужой ключ не роняет прогон» и «форма учтена в `flat_shape_claims`».
- [ ] A7. Доктрина рукава: `context_id=None` **не делать**; добавить `refused_arm_claim_refs` (10 claim'ов в 3 прогонах) и аудит. Подсказка в промпте «цитируй рукав дословно» **отложена**: она меняет `PROMPT_VERSION` и требует отдельного Контура Б; в 11.A работает счётчик и аудит, промпт не тронут (решение зафиксировано в §6.12 роадмапа).
- [ ] A8. Исправить §3.3 и §5 отчёта Захода 7; новый отчёт `docs/reports/2026-12-06-z11-extract-v3.md` по шаблону §4.1 с двумя базовыми линиями (v2: 445; v3: 599) и разложением отказов.

**Запрещено.** Расширять `_CLAIM_KEYS`/`_RESPONSE_KEYS`; принимать плоские ключи при наличии `facets` без проверки равенства; писать `EntityNode` из `ambiguous/unmatched`; ставить `context_id` на отбракованный рукав; менять `PROMPT_VERSION` дефолта.

**Ворота 11.A.**
1. Контур А: workspace + `bench/audit` — `exit 0`.
2. `--replay-receipts`: 445 базовых, 599 после нормализации (`normalized_facets=154`, `flat_shape_claims=167`); `claims_rejected=47` раскладывается без остатка: comparator 16, context-facet 1, long 10, quote 10, arm 10; сумма причин равна отказу; ни одного «немого» отказа.
3. Свежая БД без ручного seed: `run` → `entity >= 1`, `mentions >= 1`, `GET /api/runs/{id}/bio` отдаёт ≥1 CURIE; повторный прогон — 0 новых узлов.
4. Контур Б N=5 на `golden_8` новым компилятором: квитанции в git, `median [min..max]`, `failed 0`; отчёт v3.
5. Инварианты: ни одного claim без quote_offsets; ни одной сущности без `curie`; `ambiguous` не превращён в узел.

---

### 11.B. Память, контроль, экспорт (4 дня)

**Цель.** Сервер перестаёт быть одноразовой сессией: история, старые запуски, темы, экспорт, отмена и честный статус зума переживают рестарт и закрытую вкладку.

**Объём и файлы.** `packages/lise-web/src/lise_web/{runs.py,app.py,views.py,services.py}`, `frontend/src/{hooks/useRun.ts,components/*,tabs/PrismaTab.tsx}`, `packages/lise-web/tests/*`, `CONTRACT.md`.

**Контракты.**
- `RunRegistry.hydrate(limit=200)` при старте: читает `corpus_runs` (+ `run_selection_log`, `payload.plan`), строит `RunRecord(status="completed", result=None)`; результат поднимается лениво через `swarm.replay(run_id)` при первом `GET /runs/{id}`.
- `GET /api/runs` — из реестра, реестр после гидратации содержит и старые; `GET /api/runs/{id}` работает для любого сохранённого run (404 только если нет ни в памяти, ни в БД).
- `DELETE /api/runs/{run_id}`: `running` → `task.cancel()`, дождаться, `status="cancelled"`, вернуть 202; `finished` → 204; `zoom_task` отменяется вместе с run.
- `GET /api/runs/{id}` добавляет `zoom_status: "idle"|"running"|"failed"`.
- `GET /api/runs/{id}/bibtex` и `GET /api/runs/{id}/pack` — по пулу рана, без `topicId`; тема не нужна вовсе: скоуп пака — `lineage.run_id` рана плюс статьи пула (`export_pack(run_id=, paper_ids=)`), BibTeX — пул рана. Решение записано в §6.12 п.17 роадмапа; topic-эндпоинты сохранены.
- Ошибки: `missing_key`, `rate_limited`, `upstream_timeout`, `empty_pool`, `no_fulltext` с человеческой подсказкой; `GET /api/health?deep=1` проверяет БД, ключ, dist, pack.
- Живой счётчик токенов: `ResearchSwarm` эмитит `SwarmEvent("usage", ...)` после каждого вызова модели с накопленными `prompt_tokens`, `completion_tokens`, `extractor_calls`; `runs.py` складывает их в `record.counters` и отдаёт в `GET /api/runs/{id}` (`spend_live`) и в SSE-кадре `usage`; UI показывает счётчик во время прогона, финальные числа — из манифеста. **Цены и ETA нет** — только реальные токены.

**Задачи.**
- [x] B1. Гидратация реестра (`hydrate(200)`) и ленивый `swarm.replay`; тест «создали run → новый `create_app` на той же БД → список и открытие работают, матрица совпадает»; плюс tampered-manifest → `failed/manifest_mismatch`.
- [x] B2. Run-scoped `GET /api/runs/{id}/bibtex|pack` — скоуп `lineage.run_id` + пул (тема не нужна, `ensure_topic_for_run` не понадобился); UI-кнопки экспорта всегда видимы; pack проверяется `verify_pack` и импортируется в чистую БД; тест изоляции от соседнего рана.
- [x] B3. `DELETE /api/runs/{id}` + отмена зума + `status="cancelled"`; тест с медленным фейковым роем: после DELETE новых вызовов нет, `spend_live` зафиксирован; 202/204/404 и cap ожидания 2 с.
- [x] B4. `zoom_status` и фронт: опрос summary до `idle/failed`, ошибка показывается, stale-матрица не диспатчится, пять `null`-ответов считаются ошибкой.
- [x] B5. Таксономия ошибок (401/403/429/timeout/empty_pool) + `GET /api/health?deep=1` + баннер ключа; тесты на коды и на отсутствие сырого текста в проводе.
- [x] B6. Живой счётчик токенов: `SpendLedger(on_call)` → `usage`-кадры, `spend_live` в summary, счётчик в UI; тест: SSE-кадры накапливаются монотонно и совпадают с финальным `spend` манифеста.

**Запрещено.** Отдавать ключ или его части в API; терять spend при отмене; считать `replay` успешным при несовпадении digest манифеста.

**Ворота 11.B.**
1. Restart-тест зелёный; `manifest_sha256` старого run совпадает после replay.
2. `serve`-run отдаёт `bibtex` и `pack` (pack проходит `lise pack verify`).
3. Отмена: `cancel` ≤ 2 с, `0` новых вызовов, `status="cancelled"`.
4. Зум: успех и ошибка видны в UI; при пяти `null`-ответах статус `failed`, старая матрица не выдаётся за новую.
5. Расход токенов виден в реальном времени и совпадает с финальным `spend`; цены и ETA в UI нет.

---

### 11.C. Доставка и данные (8 дней)

**Цель.** Учёный с Docker и без терминала получает работающий продукт и корпус своей области за минуты, а не за сборку озера.

**Объём и файлы.** `Dockerfile`, `.dockerignore`, `docker-compose.yml`, `.github/workflows/{docker,release}.yml`, `src/lise/cli.py` (`setup`), `packages/lise-web/src/lise_web/{serve.py,cli.py,settings.py}`, `packages/lise-web/frontend/src/pages/Settings.tsx`, `bench/packs/`, `docs/PACKS.md`.

**Контракты.**
- Docker: multi-stage (node build → python 3.13-slim), `/data` volume, `HEALTHCHECK`, entrypoint `lise-web serve --data-dir /data`; образ `ghcr.io/wevelostdancin/lise:<version>`.
- `~/.config/lise/config.toml` (0600): `[model] model/base_url/api_key_env`, `[data] dir`, `[ui] lang`; приоритет CLI > env > файл; ключ можно хранить в keyring, но не в БД и не в логах.
- `lise setup`: создать data-dir, записать конфиг, проверить модель одним дешёвым вызовом, импортировать pack, напечатать URL.
- `lise pack build --domain <name> --lake <db> --ontology <db> --query ... --limit N --out <pack>` — **corpus pack**: только открытые тексты, лицензионные гейты, без выдуманных claim'ов.
- `lise pack fetch <name>`: скачать релизный ассет по имени + sha256; `lise pack import` без изменений.
- `GET/PUT /api/settings` (loopback): модель, base_url, язык, data-dir; ключ write-only, в ответе `"configured": true`.

**Задачи.**
- [x] C1. Dockerfile (multi-stage, non-root, `/data`, digest-pinned) + compose + healthcheck + `docker build`/smoke в CI; образ < 500 МБ проверяется джобой.
- [x] C2. Конфиг 0600 с приоритетом CLI>env>файл, `lise setup`, `serve --data-dir`, страница Settings с тестом соединения и write-only ключом.
- [x] C3. `pack build/fetch` с жёстким лицензионным гейтом и sha256; три рецепта доменов, `docs/PACKS.md`; сами ассеты (1–5k OA статей) публикуются в релизе — данных в репозитории нет.
- [x] C4. Визард первого запуска: `/api/setup/status`, импорт `.pack`, выбор модели, запуск; E2E на чистом `/data` (папка PDF — 11.D).
- [x] C5. `uv build --all-packages` и `uvx` из локального wheel; `uv publish` — за флагом `LISE_PYPI_ENABLED`, дистрибутив `lise-core` (имя `lise` на PyPI занято).

**Состояние (2026-12-06):** C1–C5 в `main`, `make check` зелёный (2046 python-тестов, 31 audit, 17 mock-E2E, 1 real-E2E; mock-E2E теперь действительно запускается — до этого гейт их пропускал). Docker-образ и его smoke проверяются только в CI: локального демона на машине нет. Реальные паки и PyPI-публикация ждут первого релиза.

**Запрещено.** Класть ключ в образ/репозиторий/логи; включать в паки закрытые тексты; делать `fetch` без проверки sha256; требовать сеть для demo.

**Ворота 11.C.**
1. На чистой машине: `docker run` → `/api/health` 200, UI 200, визард импортирует пак, вопрос отвечает.
2. `docker run` после `docker restart` → история и старый run на месте.
3. Пак из релиза импортируется офлайн, `pack verify` зелёный, лицензии соблюдены.
4. `uvx`-путь в чистом venv проходит demo.
5. Образ и паки воспроизводимы: digest в `docs/PACKS.md`, `docker inspect` совпадает.

---

### 11.D. Научная поверхность (9 дней)

**Цель.** Учёный приносит свои PDF, задаёт гипотезу и получает ответ с цитатами — без изучения матрицы.

**Объём и файлы.** `src/lise/cli.py` (`ingest-pdf`, `ingest-bibtex`), `src/lise/ingest/{pdf.py,bibtex.py}`, `packages/lise-web/src/lise_web/{views.py,app.py,answer.py}`, `frontend/src/{tabs/AnswerTab.tsx,tabs/Search.tsx,pages/Import.tsx}`, `frontend/src/i18n/`, `packages/lise-web/tests/*`, `frontend/e2e/*`.

**Контракты.**
- `lise ingest-pdf --db --artifacts --session --file X.pdf --parser grobid|docling --endpoint URL --title --authors --year --license`: `PdfExternalAdapter` → `ParsedFullText` → `attach_paper`; пустой/битый парс — отказ с причиной, не «статья без текста».
- `lise ingest-bibtex --db --file library.bib`: создаёт `Paper` по метаданным; PDF подхватывается по DOI/имени файла, если рядом.
- `POST /api/import/pdf` (multipart, лимит 50 МБ), `POST /api/import/bibtex`; отчёт по каждому файлу.
- `GET /api/runs/{id}/answer`: `{format:"markdown", markdown, citations, counts:{confirmed,conflicts,nulls,risks}, coverage, generated_at}`; детерминированная сборка из `VerdictProof`, `delta.summary`, `prisma`, `falsification`, `BioSnapshot`; ни одного предложения без ссылки на claim/число.
- `GET /api/runs/{id}/answer.md` — скачивание; `GET /api/search?q=&kind=claims|papers&limit=` — FTS5, параметризованный SQL, пустой запрос → 422.
- i18n: `ru`/`en` словари, `lang` из конфига; все строки UI вынесены.

**Задачи.**
- [x] D1. PDF-дверь (CLI + API) и BibTeX-импорт; тесты на GROBID TEI/Docling JSON, лицензионный отказ, пустой парс.
- [x] D2. Экран «Ответ» первым табом: короткий ответ, конфликты с осями, нулевые, риски переноса/off-target, «что прочитать», «ограничения»; копирование и экспорт `.md`.
- [x] D3. Поиск по корпусу в топбаре, переход в drawer/статью.
- [x] D4 — `ru/en` (431 ключ, паритет в гейте), пустые состояния и подсказки; примеры вопросов по домену из манифеста пака не сделаны: у пака нет такого поля.
- [x] D5. Фон: завершение при закрытой вкладке, тост/бейдж, «недавние» из БД, восстановление SSE (`?since=`).

**Запрещено.** Генерировать «ответ» LLM'ом в этом заходе; показывать цитату, которой нет в артефакте; импортировать PDF без лицензии; отдавать 500 на битый файл.

**Ворота 11.D.**
1. E2E: импорт PDF-фикстуры → вопрос → ответ с ≥1 цитатой → экспорт `.md` → BibTeX/pack.
2. Каждая цитата ответа открывается в drawer и совпадает с `artifact_text[start:end]`; `0` мёртвых ссылок.
3. Поиск: `0` ошибок на пустом/инъекционном запросе; лимит соблюдается.
4. `ru` и `en` проходят smoke; ключи словарей совпадают (тест паритета).
5. Закрытая вкладка: run завершается, после возврата — в истории и открывается.

---

### 11.E. Доверие и релиз (6 дней + пилот)

**Цель.** Продукт можно отдать, объяснить и улучшать по сигналу учёных.

**Объём и файлы.** `src/lise/kernel.py` (v9: `claim_feedback`), `packages/lise-web/src/lise_web/views.py`, `frontend/src/components/ProvenanceDrawer.tsx`, `.github/workflows/{live-smoke,e2e}.yml`, `docs/{USER_GUIDE,TROUBLESHOOTING,PACKS}.md`, `README.md`, `CHANGELOG.md`.

**Контракты.**
- `POST /api/claims/{id}/feedback {verdict:"wrong"|"quote_mismatch"|"ok", note?}` — локальная таблица `claim_feedback` (schema v9), `GET /api/runs/{id}/feedback`; попадает в pack export.
- CI: nightly `live-smoke` (golden_8, N=1, ключ из секрета, fork'и skip), docker smoke, e2e job; артефакты — квитанции и скриншоты.
- Документация: 30-секундный старт, «первый пак», «свои PDF», «ключ модели», «экспорт», troubleshooting по кодам ошибок.

**Задачи.**
- [x] E1. Feedback (`claim_feedback`, schema v9, append-only), `POST /api/claims/{id}/feedback`, `GET /api/runs/{id}/feedback`, кнопки в drawer, `feedback.jsonl` в паке (формат `lise.pack/3`).
- [x] E2. CI: ночной `live-smoke` (без секрета честно скипается), `e2e.yml`, docker smoke в `docker.yml`; падение live-smoke блокирует релиз.
- [x] E3. `USER_GUIDE.md`, `TROUBLESHOOTING.md`, `PACKS.md`, README/CHANGELOG; скриншоты не снимались.
- [x] E4. Релиз `v0.20.1`: tag, GitHub Release (wheels/sdists + 3 пака + SHA256SUMS), образ `ghcr.io/wevelostdancin/lise:0.20.1`; PyPI — opt-in (`LISE_PYPI_ENABLED`), дистрибутив `lise-core`.
- [ ] E5 (внешний, требует людей). Пилот 3–5 учёных: одна гипотеза, 30 минут, метрики §5; журнал сессий локально, без телеметрии; решения — в §7.

**Ворота 11.E.**
1. `v0.20.0` собран из чистого клона; артефакты скачиваются; `docker pull` работает.
2. Nightly live-smoke зелёный 3 ночи подряд (или явная запись о внешнем блокере).
3. Feedback виден в выгрузке и переживает рестарт.
4. Пилот: 5 сессий, `TTFI` и оценки записаны; список дефектов заведён в Заход 12.

---

### 11.F. Инженерный CI, инфобезопасность и open-source поверхность (3 дня)

**Цель.** Один локальный гейт — ровно то же, что гоняет CI; CI покрывает
python-матрицу, фронтенд, docker и безопасность; репозиторий выглядит и ведёт
себя как профессиональный open-source проект (README, SECURITY, CONTRIBUTING,
CoC, шаблоны issue/PR, CODEOWNERS, CITATION, CHANGELOG, dependabot, CodeQL,
dependency review, release notes).

**Стандарт — `newproj agent`** (не выдумываем свой): `Makefile` с
`check|fast|fix` → `scripts/check.sh`; `.githooks` через `core.hooksPath`
(pre-commit = fast, pre-push = check); `detect-secrets` с закоммиченным
baseline; `bandit`; `pip-audit`; CodeQL; dependabot; actions запинены по SHA;
`permissions: contents: read` по умолчанию; concurrency group;
`persist-credentials: false`.

**Объём и файлы.**
- `Makefile`, `scripts/check.sh`, `.githooks/{pre-commit,pre-push}`,
  `.secrets.baseline`, `.editorconfig`, `.gitattributes`, `.gitignore`;
- `.github/workflows/{ci,codeql,dependency-review,scorecard,docker,release,live-smoke}.yml`,
  `.github/dependabot.yml`, `.github/release.yml`, `.github/CODEOWNERS`,
  `.github/ISSUE_TEMPLATE/*`, `.github/PULL_REQUEST_TEMPLATE.md`;
- `README.md`, `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`,
  `SUPPORT.md`, `CITATION.cff`, `CHANGELOG.md`, `AGENTS.md`;
- dev-зависимости: `bandit`, `pip-audit`, `detect-secrets` в `--extra dev`.

**Контракты.**
- `make check` — единственный локальный гейт готовности, тот же, что CI:
  `uv lock --check`; ruff + format; mypy src и 5 пакетов; pytest workspace;
  `bench/audit`; `live_extract_v2 --offline-verify`; `--replay-receipts --assert-baseline`;
  `tsc --noEmit`, `npm run build`, contrast; `detect-secrets-hook --baseline`;
  `bandit`; `pip-audit` (`SKIP_NETWORK=1` пропускает шаг с явным сообщением);
  `git diff HEAD --check`.
- `make fast` — внутренний цикл перед коммитом: ruff/format/mypy/pytest +
  detect-secrets по изменённым файлам + `git diff --cached --check`;
  `make fix` — явная автофиксация; `make e2e` — Playwright mock+real;
  `make docker-smoke` — build + health + импорт пака (внешний блокер без демона).
- Git-хуки: `.githooks/pre-commit` → `check.sh fast`, `pre-push` → `check.sh`;
  обход `--no-verify` без причины запрещён; `core.hooksPath` настраивается
  документированной командой (в `.git/config`, не клонируется).
- GitHub Actions: job `check` (3.13, `UV_FROZEN=1`, тот же скрипт — required),
  `test-matrix` (3.11/3.12/3.13, pytest), `frontend` (npm ci, tsc, build,
  contrast, e2e mock), `docker` (build + smoke, после 11.C), `package`
  (`uv build` всех пакетов + `uvx` demo в чистом окружении), `codeql`,
  `dependency-review` (PR), `scorecard` (weekly, non-blocking),
  `release` (тег → артефакты + SBOM + cosign), `live-smoke` (nightly,
  ключ из секрета, fork-PR skip).
- Инфобезопасность: `bandit` (0 high), `pip-audit` (0 известных уязвимостей
  или запись CVE + план), `npm audit --omit=dev` для фронтенда,
  `detect-secrets` baseline проверен вручную и закоммичен; ключ модели только
  из env/секрета, никогда в логах, бейджах, README и образе; SBOM (CycloneDX)
  и checksums публикуются с релизом.
- Репозиторий: README (бейджи, 30-секундный старт через docker/uvx, что это,
  гарантии провенанса, скриншоты, архитектура, ссылки на docs), SECURITY
  (поддерживаемые версии, private advisory, scope, работа с секретами),
  CONTRIBUTING (dev setup, `make check`, conventional commits, PR, review),
  Contributor Covenant 2.1, SUPPORT, CITATION.cff, CHANGELOG
  (keep-a-changelog), CODEOWNERS, issue forms (bug/feature/question),
  PR template, release-note categories, dependabot (uv, npm, actions).

**Задачи.**
- [x] F1. `Makefile` + `scripts/check.sh` (check/fast/fix/frontend) +
  `.githooks` + `core.hooksPath`; `AGENTS.md` и README описывают один гейт.
- [x] F2. Инфобезопасность локально: bandit, pip-audit, detect-secrets + baseline
  (2737 находок аудированы как не-секреты), `SKIP_NETWORK` для офлайна;
  исключения B608/B105/B405/B314 обоснованы в `pyproject.toml` и SECURITY.md.
- [x] F3. GitHub Actions: ci (check/test-matrix/frontend/package), dependabot,
  dependency-review, CodeQL по стандарту newproj, scorecard; права, пины, concurrency.
- [ ] F4. `docker`, `release`, `live-smoke` workflows (после 11.C/11.E):
  SBOM, cosign, checksums, fork-skip.
- [ ] F5. Open-source поверхность: README, SECURITY, CONTRIBUTING, CoC, SUPPORT,
  CITATION, CHANGELOG, CODEOWNERS, issue/PR шаблоны, release.yml.
- [ ] F6. Защита ветки: документированные required checks (`check`, `frontend`,
  `docker`), запрет force-push и удаления; готовые `gh`-команды (выполняются
  владельцем, не агентом без доступа).

**Запрещено.** Секреты в логах, README, бейджах и образе; unpinned actions;
`permissions: write-all`; обход хуков `--no-verify` без причины; ослаблять
тесты ради coverage или гейта; публиковать релиз без checksums и SBOM.

**Ворота 11.F.**
1. `make check` — exit 0 на чистом клоне; офлайн — `SKIP_NETWORK=1` с явным
   пропуском `pip-audit`, гейт не ослаблен в остальном.
2. GitHub Actions: все job на PR зелёные (или внешний блокер записан).
3. `detect-secrets` — 0 находок после ручного `audit` baseline; `bandit` —
   0 high; `pip-audit` — 0 известных уязвимостей (или запись CVE + план).
4. Frontend: tsc/build/contrast/e2e mock зелёные в CI.
5. Docker job собирает образ и проходит smoke (или явный внешний блокер: нет
   демона — запись и готовая команда для владельца).
6. Чеклист репозитория: 30-секундный старт, security policy, лицензия,
   citation, issue/PR шаблоны, dependabot, release notes категории.

---

## 4. Definition of Done (продуктовый гейт)

Сценарий «первый день учёного» должен проходиться **на чистой машине, без терминала после установки Docker**:

1. `docker run -v lise:/data -p 8765:8765 ghcr.io/.../lise:0.20.0` → UI открывается.
2. Визард: импорт стартового пака или папки PDF ≤ 5 минут.
3. Гипотеза → «Ответ» ≤ 10 минут на паке 2k статей; в ответе ≥1 цитата **или** явное «ничего не найдено» с причинами.
4. Любая цитата открывает drawer и совпадает с текстом статьи.
5. Экспорт `.md` + BibTeX + pack; pack импортируется в чистую БД и проходит `verify`.
6. `docker restart` → история на месте, старый run открывается, `manifest_sha256` совпадает.
7. Отмена запуска ≤ 2 с; статус `cancelled`; потраченные токены записаны.
8. Расход токенов виден в реальном времени (prompt/completion/calls) и после завершения; цены и ETA нет.
9. Провенанс не ослаблен: ни одного claim без offsets, ни одной сущности без CURIE, `ambiguous` не слит.
10. Все ворота: workspace + audit + ruff/format/mypy + tsc/build/contrast + E2E + docker smoke + live-smoke.

---

## 5. Метрики продукта (меряются на пилоте)

| метрика | цель |
|---|---|
| TTFI (вопрос → первый инсайт) | ≤ 10 мин, median |
| доля запусков с непустым ответом | ≥ 80% на стартовых паках |
| цитат с разрешённым drawer | 100% |
| выживание истории после рестарта | 100% |
| отмена | ≤ 2 с, 0 новых вызовов |
| claim'ов на статью | +≥25% к базовой линии v2 (после 11.A) |
| запусков с ≥1 CURIE | ≥ 50% на биомедицинских паках |
| crash-free сессии | ≥ 99% |
| «я этого не знал» | ≥ 2 из 5 пилотов |

---

## 6. Оценка и порядок

- 11.A — 4 дня (блокирует всё).
- 11.B — 4 дня (после 11.A).
- 11.C — 8 дней (после 11.A; Docker можно начинать параллельно с 11.B).
- 11.D — 9 дней (после 11.B; PDF и ответ — параллельно внутри стадии).
- 11.F — 3 дня (локальный гейт и security — сразу; docker/release job — после 11.C).
- 11.E — 6 дней + 2 недели пилота.
- Критический путь: 11.A → 11.B → 11.C → 11.F → 11.E.

Первый коммит захода — **A1** (раздельные счётчики + replay-гейт): он маленький, немедленно повышает честность и делает все следующие числа проверяемыми.

---

## 7. Развилки, решённые явно

### 7.1. Локальный first, без хостинга
Docker + data-dir + локальный ключ. Аккаунты, аренда, multi-user и лицензионная проверка на сервере — отдельный заход после пилота. Причина: провенанс и лицензии проще сохранить, когда данные не покидают машину.

### 7.2. Сальваж отбракованного рукава отклонён
Оба ревьюера независимо назвали `context_id=None` ослаблением провенанса: claim получает условия, которых нет в проверенной цитате. Выигрыш +1 (и +6 после 11.A) не стоит инварианта. Вместо этого: счётчик `refused_arm_claim_refs`, подсказка в промпте цитировать рукав дословно, опциональный детерминированный retry только для цитаты рукава — без записи claim'а в чужие условия.

### 7.3. Нормализация плоских фасетов принята, но наблюдаема
Это сериализация, а не доказательство: цитата и offsets не трогаются, закрытый словарь и лимит 200 символов остаются. Обязательны `normalized_facets` в квитанциях/манифесте и политика коллизий (§11.A). Промпт не меняется, поэтому Контур Б — проверка нового компилятора на тех же 8 статьях.

### 7.4. Счётчик `rejected` разделяется
Причина ошибки в отчёте — смешение claim'ов и рукавов в одном числе. После 11.A `claims_rejected` и `arms_refused` живут отдельно в квитанции, `HarvestReport` и манифесте; старые квитанции пересчитываются replay-режимом.

### 7.5. PDF — только через внешний парсер
GROBID/Docling, без встроенного OCR: качество и лицензии остаются снаружи, продукт принимает структурный вывод и строит `OffsetMap`. Пустой/битый парс — отказ, не «статья без текста».

### 7.6. Ответ детерминированный
Первый экран «Ответ» собирается шаблоном из уже проверенных структур. LLM-синтез — отдельный заход после пилота, с обязательными цитатами и оценкой галлюцинаций.

### 7.7. Схема v9
`claim_feedback` — новая таблица; миграция идемпотентна, `SCHEMA_VERSION = 9`, старые БД открываются. Если фидбек получится хранить в аудите без таблицы — версия не поднимается, но запрос «покажи плохие claim'ы» должен быть индексируемым.

---

### 7.8. Цены и ETA нет
Продукт показывает только реальный расход токенов (`prompt_tokens`, `completion_tokens`, `extractor_calls`) — в реальном времени и после завершения. Оценки стоимости, биллинга и ETA в Заходе 11 нет; `token_budget` остаётся жёстким потолком.

---

## 8. Что не входит в Заход 11

- Хостинг, аккаунты, multi-user, биллинг.
- Автоматический LLM-синтез ответа.
- Zotero-плагин (только BibTeX/PDF-импорт).
- Мобильный клиент и нативные установщики (Docker покрывает).
- Полный EN-перевод документации (только UI-строки).
- Живые Ensembl/AlphaFold адаптеры: остаются честным `unsupported_source` + `ortholog_missing`; отдельный заход после пилота, если биомедицинский сценарий этого потребует.
- Поиск по озеру до импорта (озеро остаётся инструментом сборки паков).

---

## 9. Протокол приёмки захода

1. Каждая стадия — отдельный PR; ревью `hy4-flash (max)` + `mimo-v2.6-pro (max)` на 11.A и 11.C (самые рискованные), продуктовое ревью — на 11.D.
2. Ни один пункт ревью не закрывается «согласен»: либо код/тест, либо запись в §7 с причиной.
3. Числа в отчётах и §1 роадмапа обновляются тем же коммитом.
4. Заход закрывается только при выполнении §4 целиком, а не «тесты зелёные».
