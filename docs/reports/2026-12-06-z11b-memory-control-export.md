# 2026-12-06 — z11b: память, отмена и экспорт запуска

**Шапка метаданных (заполняется до прогона):**

| поле | значение |
|---|---|
| commit | этот коммит |
| corpus_id | детерминированный демо-стенд `lise-web demo` (8 CC BY статей: ретракция, выход за год, абстракт, полный текст, mouse→human контекст) + workspace-тесты |
| n | 1 детерминированный прогон (restart/export/cancel — повторяемые сценарии) + 184 web/swarm теста + real E2E 1 passed (5 mock-only skipped) + mock E2E 6 passed |
| model | `demo`: детерминированный in-process экстрактор (ключ и сеть не нужны) |
| prompt_version | не менялся (`753736e4392a` на дефолтном biomed-паке; 11.B промпт не трогает) |
| mode | `offline_replay` |

## 1. Контекст и проверяемый вопрос

11.A закрыт, 11.B по плану: сервер перестаёт быть одноразовой сессией.
Проверяемый вопрос: **переживают ли историю, старые запуски, отмену, экспорт,
статус зума и живой счётчик токенов рестарт и закрытую вкладку — без ослабления
провенанса и без цен/ETA?**

Порог успеха назван до прогона (ворота 11.B плана):

1. restart-тест зелёный; `manifest_sha256` старого рана после replay совпадает;
2. `serve`-ран отдаёт `bibtex` и `pack`; pack проходит `lise pack verify` и импортируется в чистую БД;
3. отмена ≤ 2 с, **0** новых вызовов модели, `status="cancelled"`, потраченные токены сохранены;
4. зум: успех и ошибка видны в UI; при отказе статуса старая матрица не выдаётся за новую;
5. расход токенов виден в реальном времени и совпадает с финальным `spend`; цен и ETA в UI нет.

## 2. Метод и корпус

- демо-стенд (`seed_demo_data`) прогоняется через настоящий `ResearchSwarm` с
  детерминированным экстрактором: 8 статей пула, 6 claim'ов, 2 контекста,
  ретракция и выход за год в PRISMA-логе;
- restart: тот же `corpus.db` открывается вторым `SqliteKernel` и вторым
  `create_app`; история читается из `corpus_runs`, результат — ленивый
  `ResearchSwarm.replay` на первый `GET /api/runs/{id}`;
- экспорт: `GET /api/runs/{id}/bibtex|pack` без темы; pack проверяется
  `lise.packs.verify_pack` и импортируется `import_pack` в свежую БД;
- отмена: медленный стенд (`pace_seconds=0.25`), `DELETE /api/runs/{id}`,
  затем 0.2 с наблюдения за счётчиком вызовов фейкового роя;
- живой счётчик: SSE-кадры `usage` на завершённом ране сравниваются с
  `spend` манифеста; зум на реальном стенде добавляет свои вызовы только в
  `spend_live`;
- фронтенд: Playwright real (демо-стенд, `--pace-ms 700`) и mock
  (`LISE_E2E_MOCKS=1`).

## 3. Числа

Детерминированный прогон (демо-стенд, один и тот же вход):

| метрика | значение |
|---|---|
| `spend` манифеста | prompt **4266**, completion **854**, calls **6** |
| `spend_live` после завершения | prompt **4266**, completion **854**, calls **6** — совпадает 1:1 |
| BibTeX рана | **8** записей (`@article{{...}}`), 1163 символа |
| pack рана | **4038** байт, `verify_pack.valid = true`; counts: paper 8, claim 6, context 2, hypothesis 1, links 8, artifacts 8, topics 1 |
| импорт пака в чистую БД | paper 8, context 2, hypothesis 1, claim 6; **8** цитат проверено |
| restart | в истории **1** ран, `status=completed`, `restored=true`, `manifest_sha256` совпал, `zoom_status=idle`, предупреждений нет |
| отмена | `DELETE` → **202 за 3 мс** (серверный cap ожидания 2.0 с); `status=cancelled`; сохранено **52** prompt-токена; **0** новых вызовов за 0.2 с |
| зум (демо) | `zoom_status`: `idle → running → idle`; `zoom_claims ≥ 1`; второй POST до завершения → **409** |
| зум (сломанный) | `zoom_status=failed`, `zoom_error=zoom_failed`, матрица до и после совпадает, текст исключения в ответ/SSE не попал |
| deep-health (демо) | `database ok, artifacts ok, frontend missing|ok, model_key demo, lake missing`; статус `ok` |
| deep-health (без модели) | `model_key=missing`, статус `degraded` |

Ворота:

| ворота | результат |
|---|---|
| `pytest` workspace (5 пакетов + `tests`) | **1852 passed** |
| `bench/audit` | **31 passed** |
| `ruff check` / `ruff format --check` / `mypy src` + 5 пакетов | чисто / чисто / Success (105 source files) |
| `live_extract_v2 --offline-verify` | ok (4 домена, те же `prompt_version`) |
| `live_extract_v2 --replay-receipts --assert-baseline` | exit 0 (445→599 и раскладка 47 не сдвинулись) |
| `tsc --noEmit` / `npm run build` / `contrast-check` | ok / ok / all pairs ≥ 4.5:1 |
| E2E real | **1 passed**, 5 mock-only skipped, 5.3 с |
| E2E mock | **10 passed**, 16.0 с |

## 4. Пределы

- демо-стенд — детерминированный экстрактор: числа токенов здесь проверяют
  **арифметику счётчика** (кадры = финальный `spend`), а не живое поведение
  провайдера; живой расход проверялся в 11.A (5×8, deepseek) и будет проверен
  на живом ране в 11.C/11.D, когда появится `serve` по умолчанию с ключом;
- отмена измерена на пути, где задача ждёт `asyncio.to_thread`: HTTP-запрос
  модели, уже ушедший в поток, дописывает результат и отбрасывается; прервать
  его извне нельзя — гарантия «0 новых вызовов» именно про новые вызовы.
  Поэтому на реальном провайдере задержка DELETE будет ≤2 с (cap), а не 3 мс;
- восстановленный ран не имеет in-memory волновых кадров: телеметрия волн
  пустая, воронка PRISMA и матрица пересчитываются replay'ем; это названо, а
  не симулировано;
- `no_fulltext` предупреждение проверено на пустом deep-пуле в юнит-тесте,
  на демо-стенде его нет (там полные тексты читаются);
- объём истории ограничен `MAX_HISTORY = 200`: более старые манифесты
  остаются в БД, но в список не попадают, и открыть их из UI нельзя — список
  истории единственная точка входа. Граница названа; при необходимости лимит
  поднимается аргументом `hydrate(limit)` / `RunRegistry(max_history=)`.

## 5. Решение

**Принято.** Ворота 11.B выполнены, провенанс не ослаблен:

- ни одного claim'а без offsets, ни одной сущности без CURIE — 11.B не пишет
  claim'ов, только читает; новые эндпоинты ничего не мутируют, кроме отмены;
- replay не считается успешным при несовпадении дайджеста: такой ран получает
  `failed`/`manifest_mismatch`, а не показанную матрицу;
- `spend_live` и манифест не смешиваются: после зума счётчик честно больше
  манифеста, и это записано в контракте, а не спрятано;
- цены и ETA отсутствуют: UI показывает только реальные токены.

**Отклонение от буквы плана (записано, не спрятано).** План предполагал
`ensure_topic_for_run` — тему, создаваемую на лету и переиспользуемую для
экспорта. Реализован более честный скоуп: `export_pack(run_id=, paper_ids=)`
берёт сущности по `lineage.run_id` и статьи пула, а BibTeX — пул рана.
Причина: `topic_id` — одна колонка на статью, и общая статья двух ранов
одной web-сессии при тегировании «украла» бы статью у первого рана; run-scoped
скоуп такой утечки не даёт, что и закреплено тестом изоляции.


### Что изменилось после ревью (три зоны, mimo max)

Ревью шло тремя узкими ревьюерами (lifecycle / export+usage / frontend), дерево
было заморожено на коммите `a5efd34`. Счёт: lifecycle 6/10, export+usage 7/10,
frontend 7/10. Ниже — закрытые пункты; каждый сопровождается тестом, который
падает при откате правки.

**Провенанс и память (BLOCKER + MAJOR).**
- *Матрица для испорченного манифеста.* `/matrix`, `/contexts`,
  `/falsification`, `/prisma`, `/bio`, `/bibtex`, `/pack` отдавали
  контент, потому что `ensure_result` вызывался только из `summary()`.
  Теперь гидратация проверяет формат и дайджест каждого манифеста сразу (без
  полного replay), список сразу говорит `failed`, а все контентные
  эндпоинты идут через `_content_run` и отвечают **409** на
  непроверяемый манифест. Тест: `test_a_tampered_manifest_never_serves_run_content`
  (матрица читается **первой**, до сводки).
- *Экспорт отменённого/упавшего рана терял линию.* `swarm_run_id`
  заполнялся только в `finish()` и `hydrate()`, поэтому пак отменённого рана
  содержал 0 claim'ов при живых claim'ах в корпусе. Теперь id берётся из
  первого события роя (`append`), и пак несёт собственный
  `lineage.run_id`. Тест: `test_cancel_keeps_the_lineage_a_cancelled_run_already_wrote`.
- *Сырой текст исключения в фальсификации.* Хранился `reason: str(exc)` и
  уходил клиенту. Теперь фиксированные `reason_code`
  (`no_claims`/`invalid_response`) и человеческая `reason`, текст — в лог.
  Тесты: `test_unavailable_falsification_hides_the_exception_text` и
  `test_falsification_unavailable_reason_is_a_fixed_code`.

**Управление (MAJOR).**
- *DELETE во время зума завершённого рана* возвращал 202 с `status="completed"`
  и молча снимал зум; теперь ответ `{run_id, status, stopped: "zoom"}`,
  `zoom_status="cancelled"`, `zoom_error="zoom_cancelled"` и SSE-кадр
  `follow-up zoom cancelled`. Тест: `test_delete_during_a_finished_runs_zoom_stops_only_the_zoom`.
  Правило кодов: 202 — если остановлена живая задача, 204 — если останавливать
  было нечего.
- *Алиасы переживали вытеснение записи.* При переполнении истории алиас
  вытесненного рана мог указывать на новый ран с тем же web-id. Теперь
  `_drop()` снимает запись и все алиасы на неё.
- *Поздний `finish()` после отмены* — добавлен тест
  `test_a_late_finish_does_not_resurrect_a_cancelled_run`.
- *Replay один раз* — добавлен тест `test_replay_happens_once_for_repeated_reads`
  (счётчик вызовов `replay`).

**Честность UI (MAJOR + MINOR).**
- После отмены «Токены» показывали 0: `spend` пуст, а live-счётчик
  прятался вместе с `busy`. Теперь «Токены» и «Вызовов» падают на
  `spend_live`, когда манифеста нет; текст телеметрии отменённого рана —
  «Запуск остановлен. Потраченные токены сохранены».
- `cancel()` диспатчил `cancelled` на любой успешный DELETE, включая 204
  (ран успел завершиться). Теперь фаза берётся из ответа/сводки; завершённый
  ран не превращается в остановленный.
- Failed-ран не грузил данные — теперь грузит: пул, PRISMA и экспорт у него
  есть (проверено: bibtex 200, pack 200, matrix/prisma 200).
- `pollZoom` не перепроверял поколение после `await` — баннер ошибки
  зума мог всплыть на другом ране; добавлена проверка.
- Метка `cancelled` в левой панели — «остановлен» (было «отменён»);
  input зума получил `min-height: 44px`; неиспользуемый проп `status`
  удалён; проверка «нет цен» расширена с `USD` до `USD|₽|руб`.
- E2E усилены: тест зума сначала ждёт **4 пары** (иначе «матрица не
  изменилась» ничего не доказывает), тест стопа ловит реальный DELETE-запрос
  и проверяет сохранённые токены, добавлен тест reconnect: первый SSE отвечает
  503, клиент повторяет и доходит до завершённого рана.

**Задокументированные границы (не код).** Рёбра `link` между сущностями
скоупа и `session_facts` общей web-сессии не имеют поля рана, поэтому
run-уровневый фильтр к ним неприменим; web-id — идентификатор сессии и после
рестарта даёт 404 (ран открывается по swarm-id из истории); `spend`
считает экстракторные проходы и не включает вызов фальсификатора.


**Дельта-ревью (7/10, все чекпойнты закрыты).** Ревьюер подтвердил закрытие
всех восьми пунктов и оставил три пробела в **доказательствах**, а не в коде:
очистка алиасов при вытеснении не ловилась тестом (мутация «оставить алиасы»
давала 136 passed), а три фронтенд-правки (204-гонка, данные failed-рана,
поколение в `pollZoom`) не были покрыты. Закрыто тремя тестами, и каждый
проверен мутацией — при откате правки тест падает:

| тест | мутация, на которой он падает |
|---|---|
| `test_eviction_drops_the_swarm_id_alias` | убрать вычистку алиасов в `_drop()` → 1 failed |
| e2e «stop that lost the race» | `cancel()` диспатчит `cancelled` на любой 2xx → 1 failed |
| e2e «failed run keeps its tabs» | убрать `loadData` в ветке failed → 1 failed |
| e2e «abandoned run cannot banner» (медленный status-ответ) | убрать проверку поколения после `await` → 1 failed |

Плюс тест на failed-ран с уже записанными claim'ами (падение после волн):
пак отдаёт их с собственной линией. Замечание ревьюера про формулировку
«параметризовано по всем 12 кодам» принято: параметризация покрывает 9 кодов,
ещё 3 (`manifest_mismatch`, `manifest_unavailable`, `zoom_failed`) имеют
отдельные тесты — 12/12 покрыты, формулировка в коммите исправлена следующим
коммитом.

## 6. Воспроизведение

```bash
# из чистого клона
UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev
UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest tests/ packages/lise-ontology/tests \
  packages/lise-lake/tests packages/lise-swarm/tests packages/lise-bio/tests \
  packages/lise-web/tests -q
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m pytest bench/audit -q
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m bench.platform.live_extract_v2 --offline-verify
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m bench.platform.live_extract_v2 \
  --replay-receipts --assert-baseline

cd packages/lise-web/frontend
npm_config_cache=/tmp/lise-npm-cache npm ci
npx tsc --noEmit && npm run build && node scripts/contrast-check.mjs
npm run test:e2e                      # real stand on :8791
LISE_E2E_MOCKS=1 npm run test:e2e     # mock stand
```

## 7. Проверки ворот

Все строки таблицы «Ворота» выше получены на этом коммите; полный вывод:

- workspace: `1852 passed, 1 warning in 30.32s` (warning — deprecation
  starlette TestClient, не относится к коду);
- `bench/audit`: `31 passed in 16.14s`;
- `ruff`/`format`: `All checks passed!`, `220 files already formatted`;
- `mypy`: `Success: no issues found in 105 source files`;
- `--offline-verify`: `prompt_version 753736e4392a` у biomed не изменился;
- `--replay-receipts --assert-baseline`: exit 0;
- E2E real: `1 passed (9 skipped)`; mock: `10 passed`.
