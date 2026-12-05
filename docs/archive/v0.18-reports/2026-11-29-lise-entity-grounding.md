# LISE — онтологическая привязка сущностей

**Сессия:** 29.11.2026. Апгрейд №1 из разведки: локальный словарь перестаёт быть
*источником* идентичности и становится кэшем над внешней онтологией. CURIE
принимается только при точном совпадении с артефактом, собранным из EBI OLS4;
узлы без подтверждённого термина остаются локальными, как раньше.

---

## 1. Что сделано

| часть | что | где |
|---|---|---|
| артефакт | сборка из EBI OLS4: имя → CURIE только при точном совпадении метки/синонима; фиксированный приоритет онтологий; лицензии в каждой строке | [bench/ontology/build.py](../../bench/ontology/build.py), [terms.json](../../bench/ontology/terms.json) |
| привязка | `load_terms`, `propose` (matched / unmatched / ambiguous), `service.ground_entity` | [src/lise/grounding.py](../../src/lise/grounding.py), [src/lise/service.py](../../src/lise/service.py) |
| дверь | `lise ground --db --ontology --session [--paper] [--run-id] [--limit] [--dry-run]` | [src/lise/cli.py](../../src/lise/cli.py) |
| правило | `CONTRACT.md`: `lise.grounding`, `lise.service`, `lise.cli` | [CONTRACT.md](../../CONTRACT.md) |

Правила:

- **артефакт — кэш онтологии, а не рукописный словарь**: каждая строка несёт
  онтологию, CURIE, метку, ссылку и лицензию (MeSH — с атрибуцией, Mondo/ChEBI —
  CC BY; UMLS не используется — лицензия запрещает распространение);
- **никакой догадки**: `propose` возвращает `matched` только если все имена
  узла дают ровно один термин; `unmatched` и `ambiguous` — отказы;
- **CURIE — второй ключ, а не переименование**: узел сохраняет метку и alias'ы,
  `identity_key` становится `entity:{type}:{curie}`, поэтому новая строка с тем
  же CURIE сливается в этот узел;
- **привязка одноразовая**: узел с CURIE не переименовывается, CURIE другого
  узла — `EntityConflictError` с кандидатом (слияние решает человек);
- **формат CURIE проверяется**: `PREFIX:LOCAL`. Это не формальность — OLS
  вернул для OXCT1 голое `8527` (строка mondo без префикса), и без проверки это
  стало бы идентичностью.

## 2. Замер на корпусе

Артефакт: проверено 44 имени, **15 совпало**, 29 не найдено, 0 неоднозначных,
0 ошибок сети (таймауты ретраятся и записываются как пробел, а не падение).

Привязка 22 узлов корпуса:

| статус | сколько | примеры |
|---|---:|---|
| `grounded` | **12** | myricetin → CHEBI:18152, HDL-cholesterol → CHEBI:39025, LDL-cholesterol → CHEBI:39026, psoriatic arthritis → MONDO:0011849, type 2 diabetes mellitus → MONDO:0005148, ketogenic diet → NCIT:C173168, insulin → CHEBI:145810 |
| `ambiguous` | 2 | `glucose`, `triacylglycerol` — имена указывают на разные термины, выбор не делается |
| `unmatched` | 8 | `tumor growth`, `gut microbiome`, `treatment response`, `T-cell subsets` — онтология не даёт точного термина |

Слияние по CURIE проверено на живом корпусе: новая строка
`high-density lipoprotein (HDL)` с `CHEBI:39025` пришла в тот же узел
(`method=curie`) и добавила alias; то есть будущая статья, назвавшая HDL иначе,
попадёт в тот же узел без курации.

## 3. Что это меняет

1. **Курация перестаёт быть источником идентичности** для того, что онтология
   знает: 12 из 22 узлов получили глобальный id за один проход, и это
   воспроизводимо (`build.py` + `lise ground`).
2. **Кросс-статейная идентичность теперь возможна без человека**: CURIE
   совпадает у статей, даже если написания разные.
3. **Честная граница видна**: 8 имён онтология не знает — это исходы и
   конструкции («tumor growth», «treatment response»), они остаются локальными
   концептами. Значит следующий шаг — не «привязать всё», а привязать то, что
   онтология покрывает (химия, болезни, организмы) и оставить локальные
   концепты для исходов (апгрейд №4: фасеты как сущности).

## 4. Проверки

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff check src tests        # All checks passed
UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff format --check src tests  # 87 files formatted
UV_CACHE_DIR="$PWD/.uv-cache" uv run mypy src                    # 45 files, no issues
UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest tests/ -q            # 1112 passed (+10)
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m pytest bench/audit -q  # 30 passed
uv run python bench/golden/real/verify.py --db /tmp/lise-real/real2.db  # 35/35
uv run lise ground --db /tmp/lise-real/relevance.db \
  --ontology bench/ontology/terms.json --session m3 --dry-run    # 12 would_ground, 2 ambiguous
```

## 5. Где смотреть

- [src/lise/grounding.py](../../src/lise/grounding.py) — артефакт и предложение;
  [src/lise/service.py](../../src/lise/service.py) — `ground_entity`;
  [CONTRACT.md](../../CONTRACT.md) — `lise.grounding`.
- [bench/ontology/build.py](../../bench/ontology/build.py) — сборка из OLS;
  [terms.json](../../bench/ontology/terms.json) — артефакт (15 терминов).
