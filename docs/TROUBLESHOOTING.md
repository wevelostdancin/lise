# Устранение неполадок (lise 0.21.0)

Разбор по симптомам. Для каждого указан точный код/путь и команда проверки.
Лог фонового сервера: `~/.local/share/lise/lise-web.log`, в Docker — `docker logs lise`.
Сырой текст ошибки провайдера в ответ API не попадает: в проводе только код и
человеческая подсказка, подробности остаются в логе. Не выкладывайте в issue
строки, содержащие ключ или заголовки запросов.

## Порт 8765 занят

**Симптом.** `lise-web start` пишет `lise-web is already running ... (pid N)` или
`did not answer http://127.0.0.1:8765/api/health within 30s`; `lise-web serve`
падает с `Address already in use`.

Проверка:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web status
lsof -nP -iTCP:8765 -sTCP:LISTEN
docker ps --filter publish=8765
```

**Что делать.** Если это ваш сервер — `lise-web stop` и снова `start`. Если порт
занят другим процессом, перенесите lise: `lise-web start --port 8766` (health-проба
тоже перейдёт на этот порт), либо в Docker поменяйте только хост-часть:
`-p 127.0.0.1:8766:8765`. Открывайте тот же порт, который печатает `lise-web status`.

## `cannot verify pid` / `ps is unavailable`

**Симптом.** `lise-web start: cannot verify existing pid N: ps is unavailable or
denied; refusing to start; pid file left untouched`, то же для `stop`, а `status`
печатает `status unknown ... (ps required)` и возвращает код 1.

**Код.** `launch.py::_check_pid`: PID из `lise-web.pid` проверяется командой `ps`,
а при её отсутствии — PID, который сервер сам сообщает на `/api/health`. Если
ни один источник не подтвердил, что процесс наш, состояние `unknown`, и lise
отказывается что-либо сигналить, чтобы не убить чужой переиспользованный PID.

Проверка:

```bash
curl -s http://127.0.0.1:8765/api/health
cat ~/.local/share/lise/lise-web.pid
kill -0 "$(cat ~/.local/share/lise/lise-web.pid)" && echo ALIVE || echo DEAD
```

**Что делать.** Если сервер отвечает и `pid` в health совпадает с pid-файлом,
`stop`/`status` сработают и без `ps`. Если health не отвечает, а процесс мёртв
(`DEAD`), удалите только устаревший pid-файл с проверенным путём:
`rm ~/.local/share/lise/lise-web.pid`, затем `lise-web start`. Если процесс жив,
но `ps` недоступен, остановите процесс обычным для вашей среды способом;
не посылайте `kill` на всякий случай.

## 403 на `/api/settings` и других локальных эндпоинтах

**Симптом.** `curl -i http://<host>:8765/api/settings` → `403`, detail
`settings are available on loopback only`; визард и импорт не работают.

**Код.** `app.py::_require_loopback` (fail-closed) висит на `/api/settings`,
`/api/settings/test`, `/api/setup/status`, `/api/setup/import`,
`/api/import/pdf`, `/api/import/bibtex`. Принимаются только `127.0.0.1` и `::1`
(включая IPv4-mapped); `X-Forwarded-For` игнорируется, отсутствующий client
тоже отвергается.

Проверка:

```bash
curl -i -sS http://127.0.0.1:8765/api/settings | head -1
curl -i -sS http://localhost:8765/api/settings | head -1
```

Если `localhost` резолвится в не-loopback адрес, используйте явный `127.0.0.1`.
В Docker публикуйте порт только на loopback (`-p 127.0.0.1:8765:8765`) и заходите
с хоста; обращение из другого контейнера или по внешнему IP отклонено по
конструкции. Это не решается прокси-заголовками.

## 409: манифест запуска не совпадает

**Симптом.** В истории запуск `failed`, а `/matrix`, `/answer`, `/contexts`,
`/falsification`, `/prisma`, `/bio`, `/bibtex`, `/pack` отвечают 409 с текстом
из `error_message`; сводка при этом доступна (200).

**Код.** `app.py::_content_run` и `runs.py::ensure_result`: ошибки
`manifest_mismatch` / `manifest_unavailable` входят в `_UNVERIFIED_ERRORS`.
При гидратации и при ленивом replay дайджест манифеста сверяется с сохранённым;
несовпадение означает, что содержимому запуска нельзя верить.

Проверка:

```bash
curl -s http://127.0.0.1:8765/api/runs | python3 -m json.tool | grep -E 'run_id|status|error'
curl -s http://127.0.0.1:8765/api/runs/SWARM_RUN_ID | python3 -m json.tool | grep -E 'status|error|manifest_sha256'
```

**Что делать.** Не редактируйте `corpus.db` и не подменяйте манифест вручную:
это скроет сам факт подмены. Восстановите БД и артефакты из резервной копии или
запустите вопрос заново. После рестарта старый web-id (`web-...`) даёт 404 —
используйте swarm run id из списка истории. Экспорт непроверенного запуска
недоступен намеренно.

## `SchemaError`: старая или слишком новая БД

**Симптом.** `SchemaError: incompatible lise 0.1 database: the old schema_version
table is present; start a new database or export the old one before migrating`
или `database schema version N is newer than this package (supports 13)`.

**Код.** `kernel.py::_migrate`: миграции идемпотентны и версионированы,
`SCHEMA_VERSION = 13`; всё в одной транзакции. v9 → v10 добавляет append-only
PRISMA-лог, v10 → v11 — журнал решений, v11 → v12 — вопросы и версии ответа,
v12 → v13 — роли и уверенность доказательств; старые строки не теряются.

Проверка:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise init --db ~/.local/share/lise/corpus.db
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -c "import sqlite3; c=sqlite3.connect('/Users/me/.local/share/lise/corpus.db'); print(c.execute('select version from schema_meta').fetchone())"
```

**Что делать.** Для обычной БД 0.18/0.19 достаточно открыть её новой версией:
`lise init` покажет `schema v13`. Для базы 0.1 создайте новую БД и перенесите
данные экспортом/импортом. Если версия в `schema_meta` больше 13, обновите
lise: записывать в такую БД запрещено.

## Нет ключа модели (`missing_key`)

**Симптом.** В Settings «ключ не задан»; запуск падает с кодом `missing_key` и
подсказкой `a model or embedding endpoint rejected the key; put it in the
environment variable`; `lise setup --check-model` пишет
`API key is not set in LISE_LLM_API_KEY`, а `lise-web serve` с `--model`
заканчивается кодом 2: `serve with a model needs the API key in the
LISE_LLM_API_KEY environment variable`.

**Код.** `settings.py::test_connection`, `serve.py::build_services`,
`runs.py::_transport_parts` (401/403 и упоминание api key дают `missing_key`).

Проверка (значение ключа не печатается):

```bash
printenv LISE_LLM_API_KEY >/dev/null && echo key-set
curl -s 'http://127.0.0.1:8765/api/health?deep=1' | python3 -m json.tool
curl -s http://127.0.0.1:8765/api/settings | python3 -m json.tool | grep key_configured
```

`deep=1` покажет `checks.model_key: missing` и `status: degraded`. Проверьте,
что переменная с именем из `api_key_env` (по умолчанию `LISE_LLM_API_KEY`)
экспортирована в том же шелле, откуда запускается `lise-web start`: фоновый
процесс наследует окружение. В Docker передавайте `-e LISE_LLM_API_KEY=...`.
Keyring не реализован; конфиг хранит только имя переменной. Не пишите ключ в
`config.toml`, БД, пак, логи или образ.

## Провайдер отдаёт 401 или 429

**Симптом.** Код `missing_key` (401/403) или `rate_limited` (429) в состоянии
запуска; в логе — `HTTP 401` / `HTTP 429` с номером попытки.

**Код.** `llm.py`: `DEFAULT_MAX_ATTEMPTS = 3`, повтор для 429/5xx и сетевых
ошибок с задержкой по `Retry-After` (до 60 с); 401 не повторяется.
`runs.py::_transport_parts` превращает причину в код и подсказку.

Проверка и лечение:

```bash
tail -n 50 ~/.local/share/lise/lise-web.log
curl -s -X POST http://127.0.0.1:8765/api/settings/test | python3 -m json.tool
```

При 401 проверьте значение ключа, `model` и `base_url` (включая то, что ключ
принадлежит именно этому провайдеру). При 429 дождитесь сброса лимита и
повторите запуск: три попытки уже сделаны автоматически. Не копируйте сырой
текст ответа провайдера в отчёт — он может содержать секрет.

## `lise pack verify`: merkle, sha256 или лицензии

**Симптом.** `lise pack verify` печатает `<pack>: invalid` и список причин;
`import` отказывается с `invalid knowledge pack: ...`.

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise pack verify /data/packs/crispr.pack
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise pack verify /data/packs/crispr.pack --artifacts /data/artifacts --require-artifacts
shasum -a 256 /data/packs/crispr.pack
```

**Код.** `packs.py::verify_pack`: `merkle mismatch: the archive content does not
match its manifest`, `artifact <digest> does not hash to its name`,
`manifest licenses {...} do not match the archive {...}`, дубликаты строк,
`feedback.jsonl` не в каноническом порядке, ссылки за пределы пака.
Подмена вердикта ломает merkle так же, как подмена статьи.

**Что делать.** Не импортируйте такой пак. Сверьте sha256 с таблицей в
[PACKS.md](PACKS.md) и скачайте заново. Ошибка лицензий означает, что
метаданные архива изменены относительно манифеста; лечить её ручной правкой
нельзя. Флаг `--require-artifacts` нужен, только когда объявленные в паке, но
не вложенные в него тексты должны лежать в каталоге `--artifacts`; без флага
проверяются только вложенные тексты (их sha256 обязан совпадать с именем).
Паки `lise.pack/2` читаются, `lise.pack/3` добавляет `feedback.jsonl`.

## `pack fetch`: несовпадение sha256

**Симптом.** `pack-fetch: sha256 mismatch for <name>.pack: expected <12hex>,
got <12hex>`; файл не установлен — это сделано намеренно.

**Код.** `packbuild.py::fetch_pack`: скачивание `SHA256SUMS`, точное имя
ассета, `hmac.compare_digest`, запись через `mkstemp` и атомарный `os.replace`.
Другие отказы: `checksums line N must have exactly two fields`,
`checksums entry for <name>.pack is not a sha256 digest`,
`checksums file has no entry for ...`, `unsafe filename`.

Проверка:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise pack fetch crispr --out /data/packs --sha256 66e3aabe7ef8d30c20233853947326368c7fbada6b849cbf76eae92dd7a0e93b
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise pack fetch crispr --out /data/packs --base-url file:///mirror/
```

Сверьте контрольную сумму с [PACKS.md](PACKS.md): ассет релиза мог быть
перезаписан без обновления `SHA256SUMS`, а зеркало — устареть. `--sha256`
полностью заменяет проверку по файлу сумм, `--checksums URL` подменяет его
адрес. Разрешены только схемы `https` и `file`.

## PDF: endpoint парсера отклонён (защита от SSRF)

**Симптом.** В отчёте `problem: endpoint address is not routable`,
`endpoint resolves to a non-routable address`, `endpoint must be an http(s)
URL`, `endpoint must not carry credentials`, `parser redirect to another host
is refused` или `endpoint could not be resolved`. HTTP-импорт возвращает те же
строки в `files[].problem` с кодом 422.

**Код.** `ingest/pdf.py::_validate_endpoint` и `_unsafe_address`: отклоняются
loopback, private, link-local, unspecified, multicast и числовые формы адресов,
каждый адрес из резолвинга проверяется; `_SameHostRedirectHandler` не даёт уйти
на другой хост. `import_pdf` превращает `PdfImportError` в отказ с причиной до
создания статьи.

Проверка:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise ingest-pdf --db research.db --session s1 --file paper.pdf --parser grobid --endpoint https://grobid.example.org --license 'CC BY 4.0' --json
```

**Что делать.** Под парсер нужен реально маршрутизируемый HTTP(S)-хост без
логина/пароля; `http://127.0.0.1:8070` и `http://localhost:8070` будут
отклонены, даже если GROBID поднят рядом. Проверьте DNS, порт и то, что
парсер не редиректит на другой хост. Это ограничение безопасности, а не
временная сетевая ошибка; обходить его нельзя. Заодно проверьте `--license`:
NC/unknown отклоняются до запроса к парсеру.

## Пустой ответ

**Симптом.** Вкладка «Ответ» показывает пустое состояние: 0 цитат и все
счётчики нулевые, в тексте `0 conflicts across 0 axis labels`.

**Код.** `answer.py::answer_view` собирает markdown только из matrix, PRISMA,
falsification и bio-снимка; новых утверждений и LLM-синтеза там нет.

Проверка:

```bash
curl -s http://127.0.0.1:8765/api/runs/SWARM_RUN_ID | python3 -m json.tool | grep -E 'status|error|warnings|no_fulltext'
curl -s http://127.0.0.1:8765/api/runs/SWARM_RUN_ID/matrix | python3 -m json.tool | grep -E 'pairs|summary'
curl -s http://127.0.0.1:8765/api/runs/SWARM_RUN_ID/prisma | python3 -m json.tool | grep -E 'included|eligible'
```

Возможные причины: запуск упал (`empty_pool` — пул пуст, `missing_key` — нет
ключа) или отменён; манифест не проходит проверку (см. раздел про 409);
утверждения не извлечены из пула; полных текстов нет и в предупреждении стоит
`no_fulltext` (матрица тогда построена только по абстрактам). Расширьте годы и
домен, импортируйте пак или свои полные тексты и повторите запуск. Ноль
конфликтов при ненулевых утверждениях — корректный результат, а не пустой ответ.

## Docker: контейнер `unhealthy`

**Симптом.** `docker ps` показывает `unhealthy`, либо `/` отдаёт 404/build hint.

Проверка:

```bash
docker inspect --format '{{.State.Health.Status}}' lise
docker logs --tail 100 lise
curl -s 'http://127.0.0.1:8765/api/health?deep=1' | python3 -m json.tool
docker compose ps
```

**Код.** `HEALTHCHECK` в образе и Compose опрашивает `GET /api/health` каждые
10 с через `urllib`. `?deep=1` добавляет `checks: {database, artifacts, frontend,
model_key, lake}`; `status: degraded`, если `database`, `artifacts` или
`model_key` равны `error`/`missing`. Deep-endpoint всегда отвечает 200 — это не
падение сервера.

Что проверить по полям: `database`/`artifacts` — том `/data` доступен и
принадлежит uid/gid 10001 (для bind-mount нужна смена владельца, проще
именованный том `lise-data`); `frontend: missing` — в образе нет
`/app/frontend/index.html`, пересоберите образ; `model_key: missing` — передайте
ключ через `-e`. Убедитесь, что хост-порт в `-p` совпадает с тем, куда заходите.
Если локального демона нет, тот же build и smoke выполняет CI job `docker`
(`.github/workflows/docker.yml`).
