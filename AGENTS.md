# AGENTS.md — lise

Независимый open-source проект: типизированная память исследовательского
корпуса по научной литературе. Python 3.11+, stdlib-only, uv; данные хранятся
в SQLite, объёмные материалы — в артефактах вне пакета.

## Окружение

- Зависимости: `uv sync --extra dev`; ядро и субстратные пакеты без runtime-зависимостей, у `lise-web` свои FastAPI/uvicorn/httpx.
- Глобальный `pip install` запрещён; `.venv` не коммитится.
- В песочнице: `UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev`.
- Перед первым прогоном в свежем клоне: `UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev`
  и `git config core.hooksPath .githooks` (хуки живут в `.git/config` и не клонируются).

## Проверки перед «готово»

**Один гейт — тот же, что в CI.**

```bash
make check    # полный локальный CI: линт, типы, тесты+coverage,
              # bench/audit, офлайн/replay-гейты, bandit, pip-audit,
              # detect-secrets, tsc/build/contrast, E2E mock и real (~2 мин)
make fast     # цикл перед коммитом: ruff, format, mypy, pytest, секреты
make fix      # явная автофиксация ruff/format
```

Шаги `make check` живут в `scripts/check.sh` и вызываются job'ами GitHub
Actions напрямую, поэтому локальный и удалённый гейты не расходятся. Без сети
допустимо `SKIP_NETWORK=1 make check` — пропускается только `pip-audit`, с
явным сообщением. Остальные шаги не ослабляются.

Расшифровка python-части (если скрипт недоступен):

```bash
uv lock --check
uv run ruff check src tests packages
uv run ruff format --check src tests packages
uv run mypy src packages/lise-ontology/src packages/lise-lake/src \
  packages/lise-swarm/src packages/lise-bio/src packages/lise-web/src \
  packages/lise-agents/src
uv run pytest tests/ packages/lise-ontology/tests packages/lise-lake/tests \
  packages/lise-swarm/tests packages/lise-bio/tests packages/lise-web/tests \
  packages/lise-agents/tests \
  -q --cov=src --cov=packages --cov-report=term-missing
uv run pytest bench/audit -q
uv run python -m bench.platform.live_extract_v2 --offline-verify
uv run python -m bench.platform.live_extract_v2 --replay-receipts --assert-baseline
uv run bandit -q -r src packages -c pyproject.toml --severity-level medium
uv run pip-audit --skip-editable --cache-dir .pip-audit-cache
uv run detect-secrets-hook --baseline .secrets.baseline $(git ls-files -co --exclude-standard)
```

Фронтенд (режим `make frontend`): из `packages/lise-web/frontend/` —
`npm ci` один раз, затем `npx tsc --noEmit`, `npm run build`,
`node scripts/contrast-check.mjs`, `npm run test:e2e` (реальный стенд на :8791)
и `LISE_E2E_MOCKS=1 npm run test:e2e`. Mock-E2E гоняется по **обычному**
`npm run build`: сборка с `VITE_USE_MOCKS=1` запекает демо-модуль и обходит
сетевые моки.

Живой стенд вручную: `UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web demo --port 8799`
(loopback only; `--pace-ms` замедляет только demo-извлекатель).

## Инфобезопасность

- `bandit` (SAST) и `pip-audit` (зависимости) гейтятся на medium+ и «0 известных
  уязвимостей»; `detect-secrets` сверяется с закоммиченным `.secrets.baseline`.
  Новый секрето-подобный тестовый литерал требует ручного аудита baseline:
  `uv run detect-secrets audit .secrets.baseline`.
- Секреты — только в env (`LISE_LLM_API_KEY` по умолчанию) или в `.env`
  (gitignored; `.env.example` — заглушки). Ключ не попадает в БД, манифест,
  пак, лог и образ; в тестах — только заведомо фиктивные значения.
- Известные и принятые классы: SQL собирается из внутренних идентификаторов с
  bind-параметрами (bandit B608), stdlib-XML парсится после экранирования DTD и
  лимита `MAX_XML_BYTES` (B405/B314) — подробности в [SECURITY.md](SECURITY.md).
- Actions в CI запинены по SHA, `permissions: contents: read`, без
  `persist-credentials`. Ветка `main` защищена required-checks (`check`,
  `frontend`, `package`); force-push запрещён.

## Правила

- **Контракт важнее вкуса.** Публичные сигнатуры описаны в [CONTRACT.md](CONTRACT.md);
  менять их — отдельное решение, а не побочный эффект правки.
- **Никаких импортов из loom.** Lise — самостоятельный пакет; хост зависит
  от lise, а не наоборот.
- **Правила провенанса не ослаблять.** Paper без идентификатора, claim без
  paper+locator+quote_offsets, evidence не-claim или с неизвестным relation,
  blocked без blocked_reason, перезапись версии гипотезы — всё это отказ,
  а не предупреждение. Тест на каждое правило обязателен.
- **Миграции идемпотентны и версионируются.** SCHEMA_VERSION = 13; новая колонка
  — новая версия схемы; несовместимые БД отвергаются `SchemaError`.
- **Границы пакетов — в AST-тесте.** `src/lise` не импортирует `packages/*`;
  зависимости пакетов объявлены таблицей в тесте (слой DAG:
  `lise_ontology → lise_lake → lise_swarm`, `lise_bio` — субстрат, `lise_web` —
  вершина; `lise_agents` — агентный слой над `lise`; каждый пакет — только на
  перечисленные слои). Новый пакет живёт в
  `packages/` и подключается через workspace; до объявления в таблице ему
  разрешён только `lise`.
- **Bulk data — в артефакты.** Payload ≤ 4 KiB, проверяется в
  `canonical_payload`.
- **Репозиторий — только про lise.** Данные пилота, кэши и собранные
  артефакты живут вне git (`data/`, `dist/`, `.uv-cache/` — в `.gitignore`); в коммит
  попадает код, тесты, документация и lock-файлы.
- **Коммиты** — conventional commits, английский язык: `feat(service): …`.
- **Обход хуков** `--no-verify` без причины запрещён: это снимает единственную
  локальную гарантию перед push.
