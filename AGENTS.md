# AGENTS.md — lise

Независимый open-source проект: типизированная память исследовательского
корпуса по научной литературе. Python 3.11+, stdlib-only, uv; данные хранятся
в SQLite, объёмные материалы — в артефактах вне пакета.

## Окружение

- Зависимости: `uv sync --extra dev`; runtime-зависимостей нет.
- Глобальный `pip install` запрещён; `.venv` не коммитится.
- В песочнице: `UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev`.

## Проверки перед «готово»

```bash
uv run ruff check src tests packages
uv run ruff format --check src tests packages
uv run mypy src
uv run mypy packages/lise-ontology/src
uv run mypy packages/lise-lake/src
uv run pytest tests/ packages/lise-ontology/tests packages/lise-lake/tests -q
```

Перед первым прогоном в свежем клоне: `UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev`
(ставит и ядро, и пакеты workspace).

## Правила

- **Контракт важнее вкуса.** Публичные сигнатуры описаны в [CONTRACT.md](CONTRACT.md);
  менять их — отдельное решение, а не побочный эффект правки.
- **Никаких импортов из loom.** Lise — самостоятельный пакет; хост зависит
  от lise, а не наоборот.
- **Правила провенанса не ослаблять.** Paper без идентификатора, claim без
  paper+locator+quote_offsets, evidence не-claim или с неизвестным relation,
  blocked без blocked_reason, перезапись версии гипотезы — всё это отказ,
  а не предупреждение. Тест на каждое правило обязателен.
- **Миграции идемпотентны и версионируются.** SCHEMA_VERSION = 8; новая колонка
  — новая версия схемы; несовместимые БД отвергаются `SchemaError`.
- **Границы пакетов — в AST-тесте.** `src/lise` не импортирует `packages/*`;
  пакет может импортировать `lise` и `lise_ontology` (общий субстрат), но не
  другой необязательный пакет. Новый пакет живёт в `packages/` и подключается
  через workspace.
- **Bulk data — в артефакты.** Payload ≤ 4 KiB, проверяется в
  `canonical_payload`.
- **Коммиты** — conventional commits, английский язык: `feat(service): …`.
