# LISE — разведка: канонизация сущностей, поле аналогов

**Сессия:** 29.11.2026. Вопрос: словарь сущностей на тему — узкое горлышко и
топорное решение или норма? Отчёт независимого субагента (Hy4 Flash, reasoning
max, сеть) с проверкой по коду; ссылки — его.

## Вердикт

**Подозрение верно частично.** Топорно не «словарь», а **ручная курация
alias'ов на корпус** и то, что словарь считается *источником* идентичности, а не
кэшем над онтологией. Сама корпусная идентичность — рациональная политика
воздержания: не приравнивать два субъекта по совпадению написания (иначе
ложные противоречия); GraphRAG/LightRAG тоже строят корпусные графы без
онтологии.

## Что делает поле

- **Канонизация в биомедицине всегда онтологическая**: онтологии сами по себе —
  курируемые таблицы синонимов (MeSH entry terms, UMLS, Mondo, ChEBI); PubTator3
  нормализует упоминания на 35M+ публикаций, SemMedDB хранит предикации в
  UMLS-CUI. Автоматизируется не таблица, а *привязка к ней*.
- **Кандидаты генерируются обученными моделями**: BLINK (bi-encoder + reranker,
  ~6 п.п. zero-shot, 5.9M кандидатов за 2 мс), GENRE (генерация), ReLiK
  (retriever+reader, до 40× быстрее), GLiNER/GLiREL (zero-shot NER/RE),
  scispaCy как базовый NER/linking.
- **GraphRAG/LightRAG** — LLM-извлечение сущностей и сообщества, без внешней
  онтологии; **PaperQA2** — retrieval/synthesis, не канонизатор; **OpenAlex**
  отказался от ML-тегирования концептов в пользу курируемых тем; **scite**
  классифицирует интенты цитирования и прямо не оценивает доказательства.
- **Глобальные CURIEs не обязательны по определению**, но для кросс-статейных
  противоречий на практике нужны: локальные узлы + проверенный CURIE как второй
  ключ, только когда он есть у обеих сторон.

## Что уже готово в коде

`EntityNode.curie`, `resolve_entity` (CURIE владеет узлом), `identity_key` —
`entity:{type}:{curie}`. Проверено на копии корпуса: `troglitazone` и
`rezulin` с одним `CHEBI:9753` сливаются в один узел (`method=curie`), а
невиданный синоним `CS-045` разрешается по CURIE. То есть схема уже
онтологическая; не хватает **продюсера привязки** и политики слияния с уже
существующими узлами «только по имени» — сейчас это human gate
(`EntityConflictError`).

## Числа горлышка

На 163 claim'ах: 26 различных `system`, 41 `intervention`, 117 `outcome` —
**184 значения**, а узлов 22; меншены есть у 4 статей из 10. Ручная курация
линейно не масштабируется.

## Минимальные апгрейды (порядок)

1. **Оффлайн-артефакт онтологии + детерминированная проверка CURIE** (~150
   строк, 5–50 МБ, 0 зависимостей; MeSH — с атрибуцией, Mondo/ChEBI — CC BY;
   **UMLS не шипить** — лицензия запрещает распространение). Опыт: сколько из
   22 узлов и 184 значений получают проверенный CURIE, точность на 20
   размеченных упоминаниях.
2. **LLM предлагает CURIE, lise проверяет** (~100 строк host-side): принимается
   только точное совпадение с дампом; остальное — в очередь человеку.
3. **Fuzzy-кандидаты только для несматченных спанов** (~80 строк, `difflib`);
   trigram для поиска не переиспользовать — замер уже показал 0 прироста.
4. **Фасеты как сущности** `{curie, display}` (~80 строк): часть
   `scope_difference` становится реальным сравнением.
5. **Nanopub/JSON-LD экспорт** провенанса (~120 строк) — интероперабельность.

**Делать первым:** (1). **Оставить как есть:** проверка цитат по
content-addressed артефакту и append-only провенанс — это впереди большинства
инструментов доказательной медицины.

## Ссылки субагента

[scispaCy](https://aclanthology.org/W19-5034/) ·
[GLiNER](https://aclanthology.org/2024.naacl-long.300/) ·
[GLiREL](https://arxiv.org/abs/2501.03172) ·
[ReLiK](https://arxiv.org/abs/2408.00103) ·
[BLINK](https://arxiv.org/html/1911.03814v3) ·
[GENRE](https://aclanthology.org/2021.emnlp-main.604.pdf) ·
[PubTator3](https://pmc.ncbi.nlm.nih.gov/articles/PMC11223843/) ·
[SemMedDB](https://pmc.ncbi.nlm.nih.gov/articles/PMC3509487/) ·
[OpenAlex concepts retired](https://help.openalex.org/data/concepts/) ·
[GraphRAG](https://arxiv.org/abs/2404.16130) ·
[LightRAG](https://arxiv.org/abs/2410.05779) ·
[PaperQA2](https://arxiv.org/abs/2409.13740) ·
[scite](https://direct.mit.edu/qss/article/2/3/882/102990/scite-A-smart-citation-index-that-displays-the) ·
[nanopublications](https://arxiv.org/abs/1809.06532) ·
[SciFact](https://aclanthology.org/2020.emnlp-main.609/) ·
[SciClaimHunt](https://arxiv.org/abs/2502.10003) ·
[CLOZE](https://pmc.ncbi.nlm.nih.gov/articles/PMC12995549/) ·
[OM 2025](https://om.ontologymatching.org/2025/) ·
[MeSH terms](https://www.nlm.nih.gov/databases/download/terms_and_conditions_mesh.html) ·
[Mondo](http://obofoundry.org/ontology/mondo.html) ·
[ChEBI](https://github.com/ebi-chebi/ChEBI/blob/master/LICENSE) ·
[UMLS license](https://www.nlm.nih.gov/research/umls/knowledge_sources/metathesaurus/release/license_agreement.html).
