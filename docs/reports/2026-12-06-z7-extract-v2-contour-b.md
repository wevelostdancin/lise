# 2026-12-06 — z7 extract v2: доменно-осознанный промпт связывает Claim со StudyContext

**Шапка метаданных (заполняется до прогона):**

| поле | значение |
|---|---|
| commit | 7466d27 (дерево, в котором закоммичены квитанции; замер снят до коммита на том же содержимом) |
| corpus_id | `golden_8` (8 CC BY статей PMC, 35 размеченных цитат) |
| n | 5 прогонов × 8 статей (40 ответов модели); 16 подписанных артефактов, 0 кэша |
| model | `deepseek/deepseek-v4.1-flash-1017@provider=alibaba` через polza.ai, reasoning effort — по умолчанию провайдера |
| prompt_version | `753736e4392a` (biomed + `include_contexts=True`); оффлайн-версии остальных пакетов — в §3 |
| mode | live_5x |

## 1. Контекст и проверяемый вопрос

Заход 7 меняет то, что модель видит и что компилятор из её ответа принимает:

1. промпт `v2` собирается из `DomainPack`, просит фасет `dosage`, поле
   `effect_metric` и — на полном тексте — массив `contexts` с локальными
   именами рукавов, на которые claim ссылается полем `"context"`;
2. `Tier2FullTextHarvester` пишет рукава **до** claim'ов, поэтому claim
   получает настоящий `context_id` и ребро `in_context`;
3. неизвестное имя рукава — отказ claim'а (`RejectedClaim`), а не тихий
   `None`; недословный рукав стоит рукава, а не статьи.

Проверяемый вопрос: **работает ли новый шов на живых ответах модели, а не
только на синтетике, и насколько стабильны его счётчики между прогонами?**

Порог успеха назван до прогона (PLATFORM_ROADMAP §5, Заход 7, ворота 4):

- `claims > 0` и `linked > 0` в каждом из 5 прогонов — шов не пустой;
- `contexts > 0` хотя бы в 4 из 5 прогонов — модель действительно возвращает
  рукава, а не только claim'ы;
- `failed = 0` — ни одна статья не теряется из-за отказа провайдера;
- оффлайн-ветка (`--offline-verify`) остаётся зелёной при неизменном
  `PROMPT_VERSION = "8b69546a1417"` на дефолтном вызове.

## 2. Метод и корпус

`bench/platform/live_extract_v2.py`:

- `ensure_corpus("golden_8")` собирает корпус из закоммиченных JATS-байтов в
  `.bench-cache/golden_8` (пересборка `real2.db` + `verify.py` 35/35);
- на каждый прогон создаётся **новый клиент без кэша** (`LlmCache` не
  подключается), каждый прогон — свежий набор ответов; пять квитанций лежат в
  `bench/platform/receipts/2026-12-06-extract-v2/run-{1..5}.json`, в каждой —
  сырой `raw_json` каждого из 8 ответов, `prompt_version`, `schema_sha256`,
  `artifact_sha256` и `response_sha256`;
- промпт: `build_extraction_prompt(..., domain="biomed", include_contexts=True)`,
  бюджет `MAX_PROMPT_CHARS = 40 000` (промпт с контекстами ~39 080 символов);
- компиляция: `compile_contexts_salvaging` + `claims_from_response` с
  отображением `имя рукава -> context_id` — тот же код, что использует
  `Tier2FullTextHarvester`;
- таймаут одного вызова 240 с; статья, на которой провайдер не ответил,
  записывается в квитанцию как `error` и считается в `failed`, а не
  выбрасывается.

Метрики (на прогон): `claims` — скомпилированные claim'ы; `rejected` —
отказы claim'ов **плюс** отказы рукавов; `contexts` — записанные
`StudyContext`; `linked` — claim'ы с непустым `context_id`; `dosage` и
`effect_metric` — claim'ы с заполненным фасетом/полем; `prompt_tokens`,
`completion_tokens`, `failed`.

## 3. Числа

```text
run  claims  rejected  contexts  linked  dosage  effect_metric  failed  refused_arms
1      95       41        25        31      43          54          0          2
2      47       73        25        20      26          17          0          1
3      95       40        26        55      37          66          0          2
4      93       32        23        39      34          47          0          0
5     115       20        23        52      15          60          0          0
```

| метрика | median [min..max] |
|---|---|
| `claims` | **95 [47..115]** |
| `rejected` (claim'ы + рукава) | **40 [20..73]** |
| `contexts` | **25 [23..26]** |
| `linked` | **39 [20..55]** |
| `dosage` | **34 [15..43]** |
| `effect_metric` | **54 [17..66]** |
| `failed` | **0 [0..0]** |
| `prompt_tokens` | 75 553 (одинаково: корпус и промпт детерминированы) |
| `completion_tokens` | 143 801 [138 603..155 653] |

Читается так:

1. **Шов работает на живых ответах.** В каждом из 5 прогонов есть и рукава
   (`contexts` 23–26), и claim'ы, привязанные к ним (`linked` 20–55). Ноль
   провалов провайдера (`failed = 0`) — 40 из 40 ответов дошли до компилятора.
2. **Привязка не тотальна и это честно.** Модель называет рукав не у каждого
   claim'а: `linked/claims` = 33–58%. Остальные claim'ы — про сравнение
   рукавов или про находку без единственного рукава; покрывать их фиктивным
   `context_id` значило бы привязать факт к чужим условиям.
3. **Разброс `rejected` (20–73) — основная нестабильность, и он не шум.**
   В прогоне 2 старый счётчик `73` — это **72 claim-отказа + 1 отказанный
   рукав**, а не 73 claim'а. Из 72 отказов 70 приходятся на плоские фасеты
   (сериализация, принятая в 11.A) и 2 — на цитату, не найденную в тексте.
   5 claim'ов в этом прогоне ссылались на `arm_1` — отказанный рукав. По всем
   пяти прогонам в 3 из них всего 5 отбракованных рукавов и 10 ссылок на них;
   `context_id = None` не ставился: claim ушёл бы в чужие условия.
4. **`dosage` заполняется нестабильно (15–43 на 95 claim'ов).** Модель
   ставит фасет, когда текст называет дозу; на обзорных статьях её почти нет.
   `effect_metric` заполняется чаще (54 из 95) — там, где авторы дают число.


## 4. Пределы

- **n = 5 прогонов × 8 статей.** Это измерение дисперсии шва, а не качества
  извлечения: в прогоне нет судьи, поэтому здесь нет `matched/35`. Сравнивать
  эти числа с историческими `25/35` нельзя — там другой промпт, другой
  бюджет и разметка человека-разметчика по 35 claim'ам.
- **Один домен.** Живой прогон сделан на `biomed`; остальные три пакета
  проверены только оффлайн (`--offline-verify`): их промпт детерминирован,
  но живой ответ модели на них не записан.
- **Провайдерская дисперсия не отделена от модели.** Все прогоны — одна
  модель (`deepseek-v4.1-flash`). Это не сравнение моделей и не оценка
  «лучшего» маршрута.
- **Замер на одном маршруте доступа к тексту.** Корпус собран из JATS
  (`parse_jats`), а не из PDF/LaTeX; для других парсеров рукава и цитаты
  могут вести себя иначе.
- **`hy4-flash` на этом шве не прошёл:** два подряд вызова на 39k-промпте
  вернули пустой `content` при `finish_reason=length` (281 с), хотя
  `reasoning_effort="low"` был выставлен. Это свойство маршрута (то же
  наблюдалось 29.11.2026 на бюджете 8), поэтому Контур Б выполнен на
  `deepseek-v4.1-flash`, которым записаны исторические квитанции golden_8;
  выбор модели зафиксирован в §6.

## 5. Решение

**Принято.** Промпт `v2` становится промптом глубокого чтения
(`Tier2FullTextHarvester` всегда зовёт его с `include_contexts=True` и доменом
плана), а дефолтный вызов `build_extraction_prompt` остаётся побайтово прежним
(`PROMPT_VERSION = "8b69546a1417"`, `SCHEMA_SHA256 = "81c2cbbbbbec"`) — это
проверяет оффлайн-ветка и тест на дрейф.

Что меняется в коде по итогам замера:

- `Tier2FullTextHarvester` пишет рукава **до** claim'ов и передаёт
  отображение `имя -> context_id` компилятору; claim с неизвестным рукавом —
  `RejectedClaim`.
- Плохой рукав стоит рукава, а не статьи
  (`compile_contexts_salvaging`): в прогоне 2 один недословный рукав стоил
  72 claim-отказов и 1 отказанного рукава — но не 73 claim'ов. Старый
  `rejected` складывал эти два числа, поэтому отчёт прочитал их как одно.
  Раскладка: 70 плоских фасетов, 2 quote not found; 5 claim'ов ссылались на
  `arm_1`. В 3 из 5 прогонов зафиксировано 5 отбракованных рукавов и 10
  ссылок на них.
- Оффлайн-ворота версий для четырёх пакетов зафиксированы в
  `bench/platform/live_extract_v2.py --offline-verify`: biomed+contexts
  `753736e4392a`, molecular_biology+contexts `867a7ad5c841`,
  chemistry_materials+contexts `237b5f2c4ee8`,
  general_science+contexts `1d305f5b4dfb`.
- Маршрут `tencent/hy4-flash` на 39k-промпте отклонён для этого шва и
  записан в §6 PLATFORM_ROADMAP; Контур Б на golden_8 выполняется
  `deepseek/deepseek-v4.1-flash-1017`.

Ничего не «подкручено» после прогона: пороги §1 проверены как есть.


## 6. Воспроизведение

```bash
# оффлайн: без ключа, без сети; ворота версий и привязки рукава
UV_CACHE_DIR="$PWD/.uv-cache" uv run python bench/platform/live_extract_v2.py --offline-verify

# живой Контур Б: 5 прогонов, свежий кэш на прогон (кэш не подключается вовсе)
export LISE_LLM_API_KEY=...           # ключ polza.ai, только для этого шага
UV_CACHE_DIR="$PWD/.uv-cache" uv run python bench/platform/live_extract_v2.py --live \
  --runs 5 --model deepseek/deepseek-v4.1-flash-1017@provider=alibaba \
  --base-url https://polza.ai/api/v1 --concurrency 8 --timeout 240
```

Квитанции прогонов коммитятся в `bench/platform/receipts/2026-12-06-extract-v2/`;
вместе с `summary.json` они позволяют перепроверить счётчики без ключа:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run python - <<'PY'
import json, statistics, glob
runs = [json.load(open(path))["counters"] for path in sorted(glob.glob(
    "bench/platform/receipts/2026-12-06-extract-v2/run-*.json"))]
for key in ("claims", "rejected", "contexts", "linked", "dosage", "effect_metric", "failed"):
    values = [run[key] for run in runs]
    print(key, statistics.median(values), min(values), max(values))
PY
```

## 7. Проверки ворот

Все команды — из корня репозитория на дереве Захода 7, `exit 0`:

```text
uv run ruff check src tests packages bench/platform bench/audit bench/corpora   -> All checks passed!
uv run ruff format --check src tests packages bench/platform bench/audit bench/corpora
                                                                               -> 212 files already formatted
uv run mypy src                                                                -> Success: no issues found in 53 source files
uv run mypy packages/{lise-ontology,lise-lake,lise-swarm,lise-bio,lise-web}/src -> Success (5/10/12/12/7 files)
uv run pytest tests/ packages/{lise-ontology,lise-lake,lise-swarm,lise-bio,lise-web}/tests -q
                                                                               -> 1720 passed in 26.51s
uv run python -m pytest bench/audit -q                                         -> 31 passed in 16.44s
uv run python bench/build_scorecard.py --check                                 -> scorecard: ok (19 rows)
uv run python bench/platform/live_extract_v2.py --offline-verify                -> ok, 8 papers, 4 packs
```

`bench/audit` прогонялся при **удалённом `/tmp/lise-real`** и без сети:
корпуса аудита собираются офлайн через `bench.corpora.loader` (см. §6.8
PLATFORM_ROADMAP).

