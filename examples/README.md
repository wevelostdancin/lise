# Examples

`quickstart.py` — исполнимый пример ядра: артефакт, цитата с точными offsets,
отказ на подделанную цитату, гипотеза с evidence и `citecheck`.

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run python examples/quickstart.py
```

Только stdlib и `lise`; временная БД и артефакты создаются в temp-каталоге.
Пример гоняется в локальном гейте `make check` и в CI, чтобы не устаревал.

Историческая (non-normative) спека v0.11 лежит в
[docs/archive/v0.11-spec](../docs/archive/v0.11-spec/2026-11-27-lise-spec-historical.md).
