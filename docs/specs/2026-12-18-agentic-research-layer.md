# Агентный исследовательский слой Lise (Заход 17)

**Дата:** 2026-12-18
**Статус:** реализовано (2026-12-18)
**Связанные документы:**
- Публичный контракт ядра: [CONTRACT.md](../../CONTRACT.md)
- План реализации: [2026-12-18-pass-17-agentic-layer.md](../plans/2026-12-18-pass-17-agentic-layer.md)
- Дорожная карта: [PLATFORM_ROADMAP.md](../plans/PLATFORM_ROADMAP.md)

---

## 1. Назначение

Lise сегодня — детерминированный субстрат и детерминированный конвейер:
`QueryPlanner` фиксирует план до первого вызова модели, три волны (`Tier1`
абстракты, `Tier2` полный текст, `Tier3` zoom-in) зашиты, а LLM вызывается как
stateless-функция `prompt -> JSON` (extractor, falsify, claimcheck). Это даёт
воспроизводимость и аудит, но не даёт открытого исследования: агент не может
пойти по цитате в смежную область, расширить синонимы по ходу, вернуться к
статье после конфликта или перепланировать.

Цель захода — добавить **агентный слой для нашего роя**, не ослабляя
детерминированный слой:

- агент (LLM) управляет исследованием: ищет, читает, извлекает, синтезирует,
  формирует гипотезы и интерпретацию;
- детерминированный слой проверяет и записывает: провенанс claim'ов, журнал
  решений, версии ответа, покрытие, манифест и replay;
- MCP — узкая талия, через которую агент получает доступ к ресурсам и
  записи; инструменты MCP — тонкие обёртки над теми же сервисами `lise`, а не
  второй путь записи.

**Формула:** агент решает, протокол проверяет и записывает. Детерминированный
слой — не клетка, а бухгалтерия: чем свободнее агент, тем он нужнее.

## 2. Что уже есть и не переделывается

- `lise.models`, `lise.service`, `lise.kernel`: провенанс, `attach_claim`,
  `create_hypothesis`, `add_evidence`, `update_hypothesis`;
- `lise.questions`: вопрос как объект, append-only версии ответа, `cited_tokens`,
  `corpus_state`, `config_state`, diff;
- `lise.decisions`: append-only журнал решений с причиной и digest'ами вызова;
- `lise.llm`: единственный сетевой POST-путь, ретраи, кэш, offline-режим;
- `lise.extractor.resolve_quote_offsets`: точные offsets цитаты;
- `lise-swarm`: детерминированный массовый путь; остаётся как есть;
- `lise-web`: UI учёного; в этом заходе не меняется.

## 3. Архитектура

```mermaid
flowchart LR
  S[Учёный: вопрос + параметры] --> A[ResearchAgent: LLM tool loop]
  A -->|MCP tools/call| M[MCP-сервер lise-agents]
  M --> T[ToolRegistry: те же обработчики]
  T -->|read| C[(lise corpus / artifacts)]
  T -->|validated write| G[Ворота lise: claim, coverage, decisions, hypothesis, answer]
  A -->|transcript| R[(corpus_runs + artifact)]
  R -->|verify/replay| V[Аудит без вызовов модели]
```

### 3.1. Пакеты

- `src/lise` — детерминированный субстрат. Единственное расширение:
  `lise.llm` получает tool-calling (`ChatRequest`/`ChatResponse`/
  `complete_chat`). Закрытые словари `lise.decisions` не меняются: их
  значения продублированы SQL-триггером схемы v11, а повышение схемы вне
  объёма захода; агент пишет решения существующими stage/action/subject_kind.
- `packages/lise-agents` (`lise_agents`) — новый workspace-пакет, зависит
  только от `lise` и stdlib. Содержит: `framing.py`, `prompts.py`, `tools.py`,
  `author.py`, `mcp.py`, `transcript.py`, `agent.py`, `cli.py`.
- `lise-swarm` и `lise-web` не импортируют `lise-agents` в этом заходе.

### 3.2. Агентный цикл

`ResearchAgent.run(Brief)` — OpenAI-совместимый tool-calling loop:

1. Регистрирует ран в `corpus_runs` (`add_run`) до первого вызова модели.
2. Системный промпт: роль (редактируемая) + список инструментов +
   **код-овн хвост** `UNTRUSTED_DATA_RULES`, который нельзя убрать ролью.
3. Сообщение пользователя — brief (вопрос, домен, ограничения, заметки
   оператора); это доверенный ввод оператора.
4. Каждый вызов модели: `complete_chat`; запись `call_digest`, `response_digest`,
   токенов, `finish_reason`. При `tool_calls` — вызов инструментов через
   `ToolProvider`; каждый результат оборачивается в nonce-рамку данных и
   возвращается как `role=tool`.
5. Завершение: агент обязан вызвать `record_synthesis`. Если он ответил текстом
   без синтеза — один доверенный nudge; если снова нет — статус `incomplete`.
6. Бюджет: `max_turns`, `max_tokens`, `max_seconds`; при исчерпании —
   `budget_exhausted` (или `completed`, если синтез уже записан).
7. В конце — `write_transcript`: транскрипт кладётся в `ArtifactStore`,
   манифест с хешами — в `corpus_runs.payload`.

### 3.3. Инструменты (MCP)

Все инструменты — тонкие обработчики над `lise`-сервисами; ошибки домена
возвращаются как `isError`, а не как исключение наружу. Список:

| Инструмент | Аргументы | Что делает |
|---|---|---|
| `get_corpus_overview` | — | counts, topics, overview |
| `search_corpus` | `query, kind=paper\|claim, limit, cursor` | `CorpusStore.search_page` |
| `search_blocks` | `query, paper_ids?, limit` | `search_paper_blocks` |
| `get_paper` | `paper_id` | payload, artifact, claims count, coverage |
| `read_paper` | `paper_id, offset, limit<=12000` | точный текст артефакта |
| `list_paper_claims` | `paper_id, limit` | claim'ы статьи |
| `get_claim` | `claim_id` | payload claim'а |
| `list_conflicts` | `topic_id?, outcome_class?, limit` | `corpus_conflicts` |
| `list_hypotheses` | `topic_id?, limit` | гипотезы |
| `get_hypothesis` | `hypothesis_id` | payload, версии, evidence |
| `get_question` | `question_id` | вопрос и версии |
| `list_run_decisions` | `run_id?, stage?, limit` | журнал решений |
| `record_claim` | `paper_id, text, quote, locator, facets, effect_metric?, context_id?` | offsets из цитаты -> `attach_claim` |
| `record_coverage` | `paper_id, pass_kind, scope_key, claims_written, truncated, omitted_locators` | `paper_coverage` |
| `record_decision` | `stage, subject_kind, subject_id, action, reason, reason_code?, citation_token?, payload?` | `record_decision` |
| `create_hypothesis` | `text, note?` | `create_hypothesis` |
| `add_evidence` | `hypothesis_id, claim_id, relation, confidence, certainty, certainty_reasons, justification` | `add_evidence` |
| `update_hypothesis` | `hypothesis_id, status, note?, blocked_reason?` | `update_hypothesis` |
| `record_synthesis` | `text, cited_claim_ids, hypothesis_ids, limitations, open_questions, confidence, question_id?, note?` | `append_answer` |

### 3.4. MCP-сервер и клиент

- stdio, newline-delimited JSON-RPC 2.0, без внешних зависимостей;
- поддерживаются `initialize`/`notifications/initialized` (2025-06-18) и
  stateless-запросы (2026-07-28);
- методы: `ping`, `tools/list`, `tools/call`, `resources/list`,
  `resources/templates/list`, `resources/read`;
- ресурсы: `lise://corpus/overview`, `lise://questions`,
  `lise://paper/{id}`, `lise://paper/{id}/text`, `lise://claim/{id}`,
  `lise://hypothesis/{id}`;
- `tools/call` принимает `_meta` с digest'ами вызова, чтобы `record_decision`
  ссылался на конкретный вызов модели;
- `McpClient` (subprocess) реализует `ToolProvider`; CLI умеет
  `--transport inprocess|mcp`.

### 3.5. Авторский слой (синтез и интерпретация)

Синтез — не evidence. Он хранится как версия ответа вопроса
(`question_versions.answer`) через `append_answer`:

```json
{"kind": "synthesis", "text": "...", "cited_claim_ids": ["..."],
 "hypothesis_ids": ["..."], "limitations": ["..."],
 "open_questions": ["..."], "confidence": "high|moderate|low"}
```

- `cited_claim_ids` обязаны существовать и быть claim'ами; их `citation_token`
  идут в `cited_tokens`;
- `corpus_state` собирается из статей цитируемых claim'ов (retracted,
  allowed_use);
- `config_state` — `{model, prompt_version, seed, temperature}`;
- payload ≤ 4096 байт (существующий лимит `MAX_PAYLOAD_BYTES`);
- версия ответа append-only и привязана к `run_id`; diff версий объясняет
  изменение по трём причинам (новые статьи / корпус / конфигурация).

### 3.6. Транскрипт и аудит

Транскрипт (`format: lise.agent/1`) хранится в `ArtifactStore`; манифест в
`corpus_runs.payload` содержит `transcript_sha256`, `messages_sha256`,
`calls_sha256`, `tool_calls_sha256`, `answer`, `usage`, `status`. Финализация
пишет якорь в append-only журнал `agent_decisions` (`transcript_sha256` и
`manifest_sha256`); повторный `write_transcript` для того же рана — отказ.
Модельные строки (content, tool call id/name/arguments, brief) редактируются от
API-ключа до записи в транскрипт; небезопасное имя инструмента санитизируется
для поля рамки, а не роняет ран.

`verify_run` (audit replay) не вызывает модель и ничего не пишет:

- сверяет sha артефакта и хеши разделов с манифестом;
- сверяет якорь в `agent_decisions` с `transcript_sha256` и digest'ом манифеста:
  согласованная перезапись артефакта и манифеста без журнала не проходит;
- сверяет `calls[i].response_digest` с digest'ом assistant-сообщения;
- сверяет каждый tool call с tool-сообщением и его digest'ом;
- требует успешный tool call `record_synthesis` для синтеза и `completed`-рана;
- сверяет `answer` с `question_versions` (версия, `answer_sha256`, `run_id`);
- проверяет, что процитированные claim'ы и токены существуют.

`replay_run` возвращает записанный результат (ответ, claim'ы, гипотезы) после
успешной верификации. «Тот же путь при повторном запуске» не обещается:
гарантируется воспроизводимость записанного и трассируемость каждого claim'а.

**Граница доверия.** Якорь в append-only журнале и хеши защищают от переписывания
транскрипта/манифеста через API и от рассогласованной подмены. Это не
криптографическая подпись: администратор БД с полным доступом может переписать и
журнал; для защиты от него нужна внешняя подпись/нотаризация, которой в заходе нет.

## 4. Безопасность и границы

- **Prompt injection:** текст статей, цитаты, поисковые сниппеты и результаты
  инструментов — недоверенные данные. Каждый результат оборачивается в
  nonce-рамку `[[LISE_DATA nonce=...]]` / `[[END_LISE_DATA nonce=...]]`;
  поддельные маркеры в данных нейтрализуются; код-овн хвост промпта нельзя
  убрать редактируемой ролью. Это совещательная, а не авторизационная граница:
  права ограничивают инструменты и ворота записи.
- **Один путь записи:** MCP и in-process агент вызывают одни и те же
  обработчики; обойти `attach_claim`/`append_answer` нельзя.
- **Секреты:** API-ключ не попадает в транскрипт, манифест, ошибки и логи;
  `LlmConfig` уже скрывает его из repr.
- **Бюджет:** открытый цикл ограничен turns/tokens/seconds; ошибка инструмента
  не роняет ран.
- **Провенанс:** ни одно правило отказа не ослабляется; `record_claim` требует
  дословную цитату и артефакт; `record_synthesis` требует существующие claim'ы.

## 5. Что не входит в заход

- Веб-UI и API для запуска агента (следующий заход);
- многоагентная оркестрация (planner/scout/critic как отдельные роли) —
сейчас один `ResearchAgent` с настраиваемой ролью;
- вызов детерминированного `lise-swarm` как инструмента агента;
- изменение доменных фасетов (`Claim` по-прежнему валидирует `outcome_class`
по глобальному словарю; не-биомед домены — отдельное решение);
- `SCHEMA_VERSION` не меняется: новых таблиц и колонок нет.

## 6. Критерии приёмки

1. `make fast` зелёный; `make check` (или `SKIP_NETWORK=1 make check`) зелёный.
2. Offline e2e: агент с fake-транспортом проходит цепочку
   `search -> read -> record_claim -> record_coverage -> create_hypothesis ->
   add_evidence -> record_synthesis`; в БД есть claim с offsets, покрытие,
   гипотеза с evidence, версия ответа с `cited_tokens`; `verify_run` — ok.
3. Подмена транскрипта/манифеста/ответа ломает `verify_run`.
4. MCP: `initialize`, `tools/list`, `tools/call` (успех и ошибка),
   `resources/list`, `resources/read`; `McpClient` поверх subprocess.
5. Prompt injection: фейковый `[[END_LISE_DATA ...]]` в тексте статьи
   нейтрализуется; хвост промпта выживает при подмене роли и не дублируется.
6. `record_claim` с неверной цитатой — отказ; `record_synthesis` с
   несуществующим claim — отказ; `append_answer` лимит 4 KiB соблюдён.
7. CONTRACT.md, AGENTS.md, README/USER_GUIDE, roadmap и plan обновлены;
   `scripts/check_contract.py` зелёный; lock-файл обновлён.

## 7. Отвергнутые альтернативы

- **Свободный цикл без детерминированного слоя.** Даёт black box и теряет
  провенанс; отвергнуто.
- **Сделать MCP единственным процессом для агента.** Лишний IPC на каждый
  вызов; in-process и MCP используют один `ToolRegistry`; MCP-транспорт
  доступен и протестирован.
- **Новая сущность/таблица для интерпретации (schema v14).** Дороже и
  дублирует уже существующий append-only `question_versions`; синтез — версия
  ответа, а не evidence.
- **Ослабить `attach_claim` ради удобства агента.** Запрещено правилами
  провенанса; offsets считаются сервером из дословной цитаты.
