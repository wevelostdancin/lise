# lise-agents

Агентный исследовательский слой над детерминированным ядром `lise`.

- **MCP-сервер** (`python -m lise_agents.mcp`): stdio JSON-RPC 2.0, инструменты
  и ресурсы ядра. Тонкая обёртка над `lise`-сервисами; отдельного пути записи нет.
- **ResearchAgent** (`lise_agents.agent`): OpenAI-совместимый tool-calling loop
  с бюджетом, nonce-рамкой недоверенных данных и обязательным `record_synthesis`.
- **Транскрипт и replay** (`lise_agents.transcript`): транскрипт в `ArtifactStore`,
  манифест в `corpus_runs`; `verify_run` проверяет цепочку без вызова модели.
- **Авторский слой** (`lise_agents.author`): синтез — версия ответа вопроса
  (`question_versions`), а не evidence; цитируемые claim-ы обязаны существовать.

Запуск:

```bash
lise-agents mcp --db corpus.db --artifacts artifacts/
lise-agents run --db corpus.db --artifacts artifacts/ --question "..." --model ...
lise-agents replay --db corpus.db --artifacts artifacts/ --run-id agent-...
```

Подробности: [docs/specs/2026-12-18-agentic-research-layer.md](../../docs/specs/2026-12-18-agentic-research-layer.md).
