# AGENTS.md — lise

Независимый open-source проект: ядро мультиагентного сервиса исследования
научной литературы (только тексты и статьи) — provenance-checked corpus
(typed entities, hypothesis rules, promotion). Python 3.11+, uv; сервисный
слой пока не реализован.

## Окружение

- Зависимости: `uv sync --extra dev`.
- Глобальный `pip install` запрещён; `.venv` не коммитится.
- В песочнице: `UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev`.

## Проверки перед «готово»

```bash
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src
uv run pytest tests/ -q
```

## Правила

- **Контракт важнее вкуса**: публичные сигнатуры описаны в `CONTRACT.md`; менять их —
  отдельное решение, а не побочный эффект правки.
- **Никаких импортов из loom.** Lise самостоятельный пакет; хост зависит от lise, не наоборот.
- **Правила провенанса не ослаблять.** Claim без paper+locator, algorithm без sha256,
  experiment_note с числами без run/artifact, supported-гипотеза без статистики —
  всё это отказ, а не предупреждение. Тест на каждое правило обязателен.
- **Миграции идемпотентны.** Новая колонка — новая версия схемы, а не ALTER наугад.
- **Bulk data — в артефакты.** Payload ≤ 4 KiB, проверяется в `canonical_payload`.
- Коммиты — conventional commits, английский: `feat(service): …`.
