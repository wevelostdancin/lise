# Руководство пользователя (lise 0.21.0)

Это практическое описание того, что работает в версии 0.21.0 (схема базы v13).
Lise — локальный инструмент: данные и ключ модели остаются на машине, телеметрии
нет, сеть используется только для провайдера модели, явного импорта и загрузки
паков/статей по запросу. Ответ на вопрос собирается детерминированно из
проверенных представлений запуска, а не генерируется моделью: каждое утверждение
в нём опирается на claim с цитатой или на число. В 0.21.0 появились версии
исследовательского вопроса (раздел 10), уверенность доказательств и журнал
решений (раздел 11), агентный слой `lise-agents` (раздел 14) и единый
ранжированный поиск с курсором (раздел 7). Вопросы, уверенность, журнал решений
и overview пока доступны через CLI и read-only API: отдельных экранов в
веб-интерфейсе для них нет.

Связанные документы: [Docker](DOCKER.md), [пакеты корпуса](PACKS.md),
[устранение неполадок](TROUBLESHOOTING.md), [публичный контракт](../CONTRACT.md).

## 1. Быстрый старт

### Docker

Образ содержит собранный интерфейс, сервер и healthcheck; на хосте не нужны ни
Python, ни Node. Опубликованный образ — в GHCR под тегом версии (`0.21.0`) и
`latest`:

```bash
docker run --rm --name lise --publish 127.0.0.1:8765:8765 --volume lise-data:/data --env LISE_LLM_API_KEY="${LISE_LLM_API_KEY:-}" ghcr.io/wevelostdancin/lise:0.21.0
```

Если тег недоступен, соберите локально: `docker build -t lise:local .` и
запустите тот же `run` с `lise:local`. Откройте <http://127.0.0.1:8765/>. Ключ при старте необязателен:
без него интерфейс работает, но `/api/health?deep=1` покажет `model_key: missing`,
а реальный запуск с моделью не пойдёт. Вариант с Compose: `docker compose up -d`,
затем `docker compose ps` (колонка STATUS — `healthy`).

### Локально из исходников

```bash
git clone https://github.com/wevelostdancin/lise.git && cd lise
UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev
(cd packages/lise-web/frontend && npm ci && npm run build)
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise setup --data-dir ~/.local/share/lise
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web start
```

`lise-web start` поднимает фоновый сервер на `http://127.0.0.1:8765` и открывает
браузер (`--no-open` — не открывать). Проверить и остановить:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web status
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web stop
```

Сборка frontend обязательна именно для локального запуска из клона: без
`packages/lise-web/frontend/dist/index.html` корень сайта отдаёт JSON с подсказкой
`the frontend build is not present; run npm run build`. В Docker-образе UI уже собран.

Офлайн-стенд без ключа, сети и своих данных (детерминированный демонстрационный
корпус, тот же интерфейс):

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web demo --no-browser
```

Адрес печатается в терминал. Стенд годен для знакомства с UI, но его данные —
не ваш корпус.

## 2. Подготовка: `lise setup`

Команда неинтерактивна и идемпотентна: создаёт каталог данных (0700), каталог
`artifacts/`, инициализирует пустую `corpus.db`, записывает конфиг и печатает
адрес и следующий шаг.

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise setup --data-dir ~/.local/share/lise
# с моделью и проверкой соединения (ключ уже должен быть в окружении)
export LISE_LLM_API_KEY="..."
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise setup --data-dir ~/.local/share/lise --model "<строка модели провайдера>" --check-model --json
```

Реальные флаги (проверены через `lise setup --help`): `--data-dir`, `--model`,
`--base-url`, `--api-key-env`, `--lang {ru,en}`, `--pack PATH`,
`--check-model` / `--no-check-model`, `--json`. Проверка модели не включена по
умолчанию: `--check-model` делает один дешёвый вызов (`max_tokens=1`) и при отказе
возвращает код 2. `--pack PATH` сразу импортирует пак в только что созданную базу.

Приоритет каждого параметра: флаг CLI > переменная окружения > файл конфига >
значение по умолчанию. Канонические переменные: `LISE_LLM_MODEL`,
`LISE_LLM_BASE_URL`, `LISE_LLM_API_KEY_ENV`, `LISE_DATA_DIR`, `LISE_LANG`.
Значение ключа по умолчанию берётся из `LISE_LLM_API_KEY`.

## 3. Первый пак: загрузка и импорт

Готовые паки (oncology-resistance, crispr, aging-metabolism) публикуются
ассетами релиза `packs-v1`; в git их нет. `fetch` проверяет sha256 по `SHA256SUMS`
и устанавливает файл только после совпадения.

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise pack fetch oncology-resistance --out ~/.local/share/lise/packs
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise pack verify ~/.local/share/lise/packs/oncology-resistance.pack
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise pack import --db ~/.local/share/lise/corpus.db --artifacts ~/.local/share/lise/artifacts ~/.local/share/lise/packs/oncology-resistance.pack
```

Импорт офлайн и транзакционен: цитаты сверяются с текстом по смещениям,
повторный импорт идемпотентен. Без сети используйте локальное зеркало:
`lise pack fetch crispr --base-url file:///mirror/ --sha256 <64-hex>`.
Контрольные суммы и устройство пака — в [PACKS.md](PACKS.md).

## 4. Визард первого запуска и Settings

Визард открывается при `needs_setup: true`, то есть когда модель не задана ни в
конфиге, ни в окружении (`GET /api/setup/status`). Пустой корпус или отсутствие
файла конфига сами по себе визард не включают. Три шага:

1. **Модель** — показывает `model`, `base_url`, имя переменной ключа и статус
   «ключ задан/не задан»; кнопка «Проверить» делает один тестовый вызов.
2. **Данные** — показывает `data_dir`, путь конфига и число статей; поле импорта
   пака принимает абсолютный путь до существующего файла, например
   `/Users/me/.local/share/lise/packs/oncology-resistance.pack`. Кнопка
   «Импортировать» печатает счётчики и число проверенных цитат. Шаг можно пропустить.
3. **Готово** — сводка и кнопка завершения.

Settings открываются шестерёнкой в верхней панели. Поля: модель, base URL, язык
(`ru` / `en`), абсолютный путь `data_dir` и write-only поле ключа. Ключ из этого
поля используется только для следующей проверки соединения: он не сохраняется
в конфиг, не возвращается в ответе и не попадает в DOM после отправки. Постоянный
ключ берётся из окружения; в Settings видно лишь статус «ключ задан». Кнопка
«Сохранить» пишет конфиг (0600), «Проверить» — один вызов с `max_tokens=1`.
Settings и визард доступны только с loopback: при заходе не с `127.0.0.1` / `::1`
API вернёт 403.

## 5. Свои PDF и BibTeX

Встроенного детерминированного PDF-парсера нет: PDF отправляется во внешний
GROBID или Docling по HTTP. Endpoint парсера должен быть публично
маршрутизируемым (`http(s)`, без логина/пароля): адреса loopback, private,
link-local и любые другие немаршрутизируемые, а также редирект на другой хост,
отклоняются защитой от SSRF. Локальный парсер на `127.0.0.1` поэтому не сработает.
Один файл — до 50 МиБ. Лицензия обязательна: CC0 / CC BY / CC BY-SA проходят,
NC и unknown отклоняются с причиной в отчёте.

Из терминала (флаги проверены через `--help`):

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise ingest-pdf --db ~/.local/share/lise/corpus.db --artifacts ~/.local/share/lise/artifacts --session my-pdfs --file ~/Downloads/article.pdf --parser grobid --endpoint https://grobid.example.org --license "CC BY 4.0" --json
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise ingest-bibtex --db ~/.local/share/lise/corpus.db --artifacts ~/.local/share/lise/artifacts --session my-pdfs --file ~/Downloads/library.bib --pdf-dir ~/Downloads --license "CC BY 4.0" --json
```

`ingest-pdf`: обязательны `--db`, `--session`, `--file`, `--parser`, `--endpoint`,
`--license`; необязательны `--title`, `--author` (повторяемо), `--year`, `--topic`,
`--run-id`. `ingest-bibtex` ищет PDF рядом с `.bib` по citation key, DOI и полю
`file`; `--pdf-dir` задаёт другой каталог. Запись без PDF становится статьёй только
с метаданными (`problem: no PDF found nearby; metadata-only paper`). Запись ни с DOI,
ни с PDF отклоняется: выдуманного идентификатора не бывает.

Тот же импорт через HTTP (только loopback, multipart, поле файлов называется
`files`; несколько файлов — несколько полей `files`):

```bash
curl -sS http://127.0.0.1:8765/api/import/pdf -F "session=my-pdfs" -F "license=CC BY 4.0" -F "parser=grobid" -F "endpoint=https://grobid.example.org" -F "author=Alice Doe;Bob Roe" -F "year=2024" -F "files=@/Users/me/Downloads/article.pdf;type=application/pdf"
curl -sS http://127.0.0.1:8765/api/import/bibtex -F "session=my-pdfs" -F "license=CC BY 4.0" -F "files=@/Users/me/Downloads/library.bib" -F "files=@/Users/me/Downloads/article.pdf"
```

Ответ всегда содержит `{"files":[{"ok", "paper_id", "full_text", "problem"}]}`
(для BibTeX добавляются `key` и `pdf`). `200` — все файлы приняты, `422` — есть отказ,
`413` — превышен лимит, `403` — запрос не с loopback. Битый файл не превращается в 500.

## 6. Запуск исследования и вкладка «Ответ»

В интерфейсе введите вопрос, выберите домен и ограничения (годы, число
абстрактов/полных текстов, бюджет токенов), затем запустите исследование. Во время
работы видны фазы, живой счётчик реальных токенов (цен и ETA нет) и кнопка
остановки. Завершённые, отменённые и упавшие запуски остаются в истории и
открываются после рестарта сервера.

Тот же запуск через API:

```bash
curl -sS -X POST http://127.0.0.1:8765/api/runs -H "Content-Type: application/json" -d "{\"question\":\"What is known about resistance mechanisms?\",\"domain\":\"biomed\",\"max_abstracts\":300,\"max_fulltexts\":40,\"token_budget\":500000}"
```

Вкладка «Ответ» — первая в рабочем столе. Она показывает вопрос, вердикт (число
пар конфликтов, число процитированных утверждений, нулевых результатов и
биологических флагов), счётчики `confirmed / conflicts / nulls / risks`, покрытие
по PRISMA-воронке и по типам текстов, затем Markdown-разделы: `Question`, `Verdict`,
`Counters`, `Coverage`, конфликты с осями (`population`, `timepoint`,
`analysis_scope`, `co_intervention`), `Nulls`, `Transfer and off-target risks`,
`What to read`, `Limitations`. Каждая ссылка-цитата в тексте открывает тот же drawer
провенанса, что и в матрице: в нём видны точные `quote_offsets` и сам фрагмент
текста. Если проверка манифеста запуска не прошла, читаемые представления отвечают
409, и вместо ответа показывается причина.

## 7. Поиск по корпусу

Строка поиска в верхней панели ищет по FTS5 и открывает найденный claim в drawer
провенанса. В 0.21.0 UI и eval используют один ранжированный вход
`search_page`: сначала AND слов запроса, затем OR с синонимами корпуса, порядок
`bm25, id`. Эквивалентный запрос:

```bash
curl -sS "http://127.0.0.1:8765/api/search?q=platelet%20clearance&kind=claims&limit=20"
curl -sS "http://127.0.0.1:8765/api/search?q=platelet%20clearance&kind=papers&limit=20"
```

`kind` — `claims` (по умолчанию) или `papers`; пустой `q` даёт 422, `limit` —
1..200. Ответ содержит `results`, `count` и `next_cursor`; курсор передаётся в
следующий запрос как `cursor=...`. Курсор непрозрачен и привязан к запросу и
эпохе записи: если корпус изменился между страницами, старый курсор даёт 400,
а не обрезанную выдачу. SQL параметризован, инъекция в `q` не меняет запрос.
CLI-аналог: `lise find --db research.db --query "..." --kind claim`.

Обзор корпуса без модели и без записи:

```bash
curl -sS http://127.0.0.1:8765/api/overview
```

Ответ — `{papers, claims, topics, groups}`: счётчики и группировка claim'ов по
`(domain, outcome_class, study_type)` из `claim_index`. Пустой корпус даёт нули
и `[]`.

## 8. Экспорт

- Markdown-ответ — кнопка «Скачать .md» в вкладке «Ответ» или
  `GET /api/runs/{id}/answer.md` (заголовок `Content-Disposition` с именем файла).
- BibTeX — кнопка экспорта в истории/PRISMA или `GET /api/runs/{id}/bibtex`:
  один `@article` на статью пула запуска.
- Пак — кнопка экспорта там же или `GET /api/runs/{id}/pack`:
  `<run_id>.lise-pack.tar.gz` формата `lise.pack/3` с merkle-корнем и `feedback.jsonl`.
  Из командной строки тот же пак: `lise pack export --db research.db --out run.pack`.

Тема для экспорта не нужна: скоуп — `lineage.run_id` запуска плюс статьи его пула.
Пока запуск выполняется, BibTeX и пак отвечают 409. Полученный пак можно проверить
и импортировать в другую базу:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise pack verify run.pack
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise pack import --db other.db --artifacts ~/.local/share/lise/artifacts run.pack
```

## 9. Обратная связь по утверждениям

В drawer провенанса под цитатой находятся три кнопки: неверно (`wrong`), цитата не
совпадает (`quote_mismatch`), верно (`ok`), поле заметки до 2000 символов и история
предыдущих вердиктов. Запись append-only: новый вердикт добавляет строку, старая не
перезаписывается. API: `POST /api/claims/{id}/feedback` с телом
`{"verdict":"wrong","note":"..."}` и `GET /api/runs/{id}/feedback`. Всё это локально:
вердикты лежат в таблице `claim_feedback`, переживают рестарт и попадают в
`feedback.jsonl` пак-экспорта; никакой телеметрии нет.

## 10. Вопрос как объект: версии и diff

В 0.21.0 исследовательский вопрос — отдельная сущность. Ключ вычисляется из
нормализованного текста, домена и темы: повторное создание с теми же данными
возвращает тот же id, а переформулировка создаёт новый вопрос. Версии ответа
append-only: каждая хранит сам ответ (JSON ≤ 4 KiB), цитаты, снимок корпуса
(`paper_id`, `retracted`, `allowed_use`) и конфигурации (`model`,
`prompt_version`, `seed`, `temperature`). Diff разделяет причины: новые и
исчезнувшие статьи, изменения ретракции/лицензии, смену конфигурации, изменения
цитат и текста ответа — и не смешивает их.

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise question --db ~/.local/share/lise/corpus.db create --text "Does metformin extend lifespan?" --json
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise question --db ~/.local/share/lise/corpus.db list --json
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise question --db ~/.local/share/lise/corpus.db show --id q... --versions --json
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise question --db ~/.local/share/lise/corpus.db answer --id q... --from-run RUN_ID --answer '{"verdict":"..."}' --json
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise question --db ~/.local/share/lise/corpus.db diff --id q... --from 1 --to 2 --json
```

`--from-run` берёт `config_state` из записи прогона; `--corpus-state` — JSON
снимка статей, по умолчанию `[]`. Веб-API вопросов только для чтения:

```bash
curl -sS http://127.0.0.1:8765/api/questions
curl -sS http://127.0.0.1:8765/api/questions/<id>
curl -sS "http://127.0.0.1:8765/api/questions/<id>/diff?from=1&to=2"
```

## 11. Уверенность доказательств и журнал решений

Роли рёбер доказательств: направленные `supports`, `refutes`, `neutral` и
ненаправленные `refines`, `context` — последние не участвуют в вердиктах
матрицы, фальсификатора и eval. У ребра есть `certainty`: `high`, `moderate`,
`low`, `very_low`. Любой уровень ниже `high` обязан назвать хотя бы одну
причину из `risk_of_bias`, `inconsistency`, `indirectness`, `imprecision`,
`publication_bias`; `high` с причинами отклоняется. Вердикты и статус гипотезы
от certainty не зависят; `lise investigate` печатает уровень и причины рядом с
evidence, а счётчики `evidence_certainty` доступны в отчёте. В веб-интерфейсе
эти поля пока не отрисовываются.

Журнал решений отвечает, почему статья или claim попал в результат и почему
соседний был отвергнут, без вызова модели:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise decisions --db ~/.local/share/lise/corpus.db --run RUN_ID --stage extract --json
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise decisions --db ~/.local/share/lise/corpus.db --citation TOKEN --json
curl -sS "http://127.0.0.1:8765/api/runs/RUN_ID/decisions?stage=extract"
```

`--run` и `/api/runs/{id}/decisions` принимают id из `corpus_runs` (swarm-run id;
неизвестный — 404). Каждая запись хранит обязательную причину, стадию, действие,
`call_digest`/`response_digest` модели, флаг кэша и токены; журнал append-only.
Манифест `lise.swarm/2` закрепляет `decisions_sha256`; audit replay проверяет
записанную цепочку без повторного вызова модели.

## 12. Где лежат данные и ключи

Каталог данных по умолчанию — `~/.local/share/lise` (или `$XDG_DATA_HOME/lise`).
`lise-web start` создаёт в нём:

| Файл | Что это |
| --- | --- |
| `corpus.db` | статьи, утверждения, запуски, манифесты, отзывы |
| `artifacts/` | полные тексты в content-addressed хранилище sha256 |
| `lake.db`, `ontology.db` | необязательные локальные озеро и онтология |
| `llm-cache.db` | необязательный кэш ответов модели |
| `lise-web.pid`, `lise-web.log`, `lise-web.lock` | pid, лог и мьютекс фонового сервера |

`corpus.db` хранит схему v13; старые БД (включая v9 из 0.20) обновляются при
открытии идемпотентными миграциями.

В Docker всем этим управляет именованный том `/data`; см. [DOCKER.md](DOCKER.md).

Конфиг — `$XDG_CONFIG_HOME/lise/config.toml` (иначе `~/.config/lise/config.toml`):
каталог 0700, файл 0600, секции `[model] model/base_url/api_key_env`, `[data] dir`,
`[ui] lang`. В файле лежит только имя переменной с ключом, не сам ключ; неизвестный
ключ или секция — ошибка, а не тихий дефолт.

Ключ задаётся в окружении (`export LISE_LLM_API_KEY="..."` для локального запуска,
`-e LISE_LLM_API_KEY=...` для Docker). Keyring не реализован: вместо него используйте
окружение или секрет шелла/менеджера секретов, который экспортирует переменную перед
запуском. Код не читает `.env` автоматически. Ключ из Settings живёт только до одного
теста, не пишется в базу, пак, манифест, лог или образ и не возвращается API.

## 13. Переключение ru / en

По умолчанию язык `ru`. Чтобы переключиться: Settings → поле «Язык» → `ru` или `en`
→ «Сохранить». Язык применяется сразу и записывается в `[ui] lang` конфига.
Изначально язык можно задать `lise setup --lang en` или `LISE_LANG=en`. Оба словаря
работают; English — второй язык, не замена русскому.

## 14. Агентный слой и MCP (`lise-agents`)

Пакет `lise-agents` добавляет открытое исследование поверх того же корпуса и тех же
ворот провенанса. Агент (LLM) сам решает, что искать, читать и синтезировать; запись
идёт только через детерминированные сервисы `lise`, а каждый шаг остаётся в
транскрипте и журнале решений.

Требуется модель с OpenAI-совместимым `/chat/completions` и поддержкой tool-calling:

```bash
export LISE_LLM_API_KEY="..."           # ключ не печатается и не пишется в БД
lise-agents run --db corpus.db --artifacts artifacts/ \
  --question "Does compound X reduce tumor growth?" --domain biomed \
  --model provider/model --max-turns 24 --max-tokens 120000
```

Агент получает 19 инструментов (поиск, чтение точного текста статьи, запись claim'а
с дословной цитатой, coverage, решения, гипотезы/evidence, синтез). Результаты
инструментов приходят в nonce-рамке как данные, а не инструкции; попытка
prompt-injection в тексте статьи не исполняется. Завершение работы — обязательный
`record_synthesis`: синтез сохраняется как версия ответа вопроса
(`question_versions`) с `cited_tokens`, `corpus_state` и `config_state`, и не
считается evidence. Ответ вернёт `run_id`, статус и `transcript_sha256`.

Аудит без вызова модели:

```bash
lise-agents replay --db corpus.db --artifacts artifacts/ --run-id agent-... --json
```

`verify_run` сверяет хеши транскрипта и манифеста, пары tool call/result,
`response_digest` каждого вызова и версию ответа в БД; подмена любого из них —
`ok: false` с причинами. Это audit replay: воспроизводится записанный прогон, а не
повторный путь модели.

MCP-сервер для наших агентов и внешних MCP-клиентов:

```bash
lise-agents mcp --db corpus.db --artifacts artifacts/ [--run-id ... --question ...]
```

Транспорт — newline-delimited JSON-RPC 2.0 по stdio; методы `initialize`,
`tools/list`, `tools/call`, `resources/list`, `resources/read`. Инструменты MCP —
те же обработчики, что и у in-process агента: обойти ворота записи нельзя.
`lise-agents run --transport mcp` гоняет тот же цикл через stdio-клиент.

Если что-то пошло не так, начните с [TROUBLESHOOTING.md](TROUBLESHOOTING.md):
там разобраны ошибки по симптомам с точными командами проверки.
