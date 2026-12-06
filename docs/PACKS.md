# Пакеты корпуса (packs)

Пак — это детерминированный tar.gz формата lise.pack/3 (паки lise.pack/2
читаются и импортируются). Внутри — канонический
JSONL с сущностями, связями, темами, фактами сессий и вердиктами по claim'ам
(`feedback.jsonl`, член формата v3), манифест с merkle-корнем и,
если лицензия разрешает, полные тексты в artifacts/<sha256>.txt. Проверка целостности —
lise pack verify, импорт офлайн — lise pack import. Сетевой доступ для импорта не нужен.

В репозитории НЕТ готовых паков на 1–5 тысяч статей: такой объём не может лежать в git.
В bench/packs/ лежат только рецепты — данные для сборки из вашего локального озера.
Готовые стартовые паки выложены ассетами релиза packs-v1 (см. ниже).

## Опубликованные стартовые паки (release packs-v1)

Три набора собраны из открытого доступа Europe PMC и опубликованы ассетами
релиза `packs-v1` (в git их нет — это данные):

| пак | статей | полных текстов | размер | sha256 |
|---|---|---|---|---|
| oncology-resistance | 210 | 208 | 3.8 MB | `48755c91d8a62c05a496625aa399e06d959816973d39160ec927295a5aa20ce4` |
| crispr | 240 | 239 | 4.7 MB | `66e3aabe7ef8d30c20233853947326368c7fbada6b849cbf76eae92dd7a0e93b` |
| aging-metabolism | 259 | 253 | 4.9 MB | `dd6afcc823b6c06287e50aae6d2b98d4d7b7afee05af871a5235e5e2f65376fd` |

Как собраны: DOI из Europe PMC по запросу домена (`OPEN_ACCESS:Y AND HAS_FT:Y`),
затем `lise ingest` с полным текстом, затем `lise pack export`. Лицензионная
политика по умолчанию отбросила все non-commercial работы (105, 78 и 58 записей)
и несколько неразрешимых — в паках только CC0/CC-BY/CC-BY-SA, claim'ы не
выдумывались: в наборах статьи и тексты, без единого синтетического claim.

```bash
lise pack fetch oncology-resistance --out /data/packs
lise pack verify /data/packs/oncology-resistance.pack
lise pack import --db /data/corpus.db --artifacts /data/artifacts /data/packs/oncology-resistance.pack
```

## Сборка из своего озера

Озеро — SQLite-база lise-lake (см. packages/lise-lake/src/lise_lake/store.py).
Сборка читает её в режиме mode=ro и ничего туда не пишет.

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise pack build \
  --domain oncology \
  --lake /data/lake.db \
  --query "cancer drug resistance therapy response" \
  --limit 1000 \
  --out oncology-resistance.pack \
  --ontology /data/ontology.db \
  --artifacts /data/open-texts \
  --license-allow cc0,cc-by,cc-by-sa \
  --json
```

- --query — обязательный поиск: каждый термин должен встретиться в заголовке или
  аннотации работы (токенизация та же, что в озере). --ontology необязателен:
  он добавляет к каждому термину синонимы с тем же curie из офлайн-индекса
  lise_ontology.
- --limit — верхняя граница кандидатов, отобранных запросом, до лицензионных
  гейтов. Кандидаты ранжируются по числу совпадений в заголовке/аннотации, затем
  по году и идентификатору — порядок стабилен.
- --artifacts DIR — каталог полных текстов. Для работы work_id = doi:10.1000/x
  имя файла — слаг doi_10.1000_x.txt (всё, кроме [A-Za-z0-9._-], заменяется на _).
  Текст нормализуется, его sha256 попадает в payload статьи, а сам текст — в
  artifacts/<digest>.txt. Символические ссылки и файлы без безопасного имени
  пропускаются. Бюджет считается в байтах: 64 МиБ на артефакт и 512 МиБ на
  весь пак — те же лимиты, что у `lise pack export`.
- --license-allow — список открытых семейств через запятую; по умолчанию
  cc0,cc-by,cc-by-sa. CC-BY-NC, CC-BY-ND, all rights reserved и неизвестные
  лицензии в список не принимаются.
- --json печатает отчёт: selected (кандидаты по запросу), written_papers,
  written_artifacts, skipped (not_open_access, license_not_allowed,
  no_identifier, bad_year, invalid_payload, invalid_artifact,
  duplicate_identity), sha256, out. Всегда выполняется
  selected == written_papers + sum(skipped.values()); отказы не проглатываются
  молча — одна мусорная строка не валит всю сборку.

Сборка воспроизводима: два прогона на одних данных дают байт-в-байт одинаковый
архив. Для этого фиксированы метаданные tar, mtime gzip, порядок членов,
канонический JSON и константная метка времени в манифесте. Озеро не хранит авторов,
поэтому в payload честно пишется authors: ["unknown"] — вымышленного автора нет.
Никаких claim'ов сборка не создаёт: пак содержит только метаданные статей и тексты,
а claim'ы позже извлекаются из текстов с проверкой провенанса.

## Рецепты

| Рецепт | Домен | Запрос |
| --- | --- | --- |
| bench/packs/oncology-resistance.json | oncology | drug resistance, targeted therapy, immunotherapy |
| bench/packs/crispr.json | genome-editing | CRISPR, Cas9, Cpf1, off-target |
| bench/packs/aging-metabolism.json | aging | caloric restriction, lifespan, senescence |

Поля рецепта: name, domain, query, terms[], sources[], limit, license_allow, notes.
query подставляется в --query; terms[] — явный словарь домена (для наполнения озера
и онтологии), sources[] — реальные источники записей в озере. Это данные, не
исполняемый код и не готовый пак.

## Публикация ассетов в GitHub Release

1. Соберите пак и запомните его sha256 из отчёта.
2. Посчитайте контрольную сумму в формате SHA256SUMS (имя должно совпадать с
   именем ассета дословно):

```bash
shasum -a 256 oncology-resistance.pack > SHA256SUMS   # macOS
sha256sum oncology-resistance.pack > SHA256SUMS        # Linux
```

3. Создайте/обновите Release https://github.com/wevelostdancin/lise/releases
   и загрудите оба ассета: oncology-resistance.pack и SHA256SUMS.
4. Адрес по умолчанию — .../releases/latest/download, поэтому fetch найдёт
   ассеты последнего релиза без дополнительных флагов. Для не-latest релиза
   передайте --base-url https://github.com/wevelostdancin/lise/releases/download/<tag>.

SHA256SUMS — общий для всех ассетов релиза: дописывайте строки, не перезаписывайте
файл при публикации нескольких паков.

## Загрузка и офлайн-импорт

Пак в полном пользовательском сценарии — [USER_GUIDE.md](USER_GUIDE.md), раздел 3.
Ошибки `fetch` и `verify` разобраны по симптомам в [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

```bash
# из последнего релиза, с проверкой по SHA256SUMS
lise pack fetch oncology-resistance --out /data/packs

# с явной контрольной суммой, без checksums-файла
lise pack fetch crispr --out /data/packs --sha256 <64-hex>

# из локального зеркала / тестов — file:// и сетевой доступ не нужен
lise pack fetch crispr --base-url file:///mirror/ --out /data/packs

# проверка и импорт без сети
lise pack verify /data/packs/crispr.pack
lise pack import --db /data/corpus.db --artifacts /data/artifacts /data/packs/crispr.pack
```

fetch скачивает <name>.pack (только схемы https и file), сверяет sha256 через
hmac.compare_digest и только потом пишет проверенные байты во временный файл
tempfile.mkstemp с уникальным именем, затем атомарно os.replace. Предсказуемый
<name>.pack.partial не используется: параллельные fetch и подложенные symlink
не могут подменить установленный файл. Он откажет при несовпадении суммы,
отсутствии записи в SHA256SUMS, дубликате имени, строке не из двух полей,
записи с ../, отсутствии ассета и небезопасном имени (../, /, абсолютные пути,
более 64 символов). --checksums URL подменяет адрес SHA256SUMS, --sha256
полностью заменяет его проверкой одной строки.

## Какие лицензии допустимы и почему нет закрытых текстов

По умолчанию пропускаются только работы с is_oa = 1 и лицензией семейства
CC0, CC-BY или CC-BY-SA (распознаются только явные маркеры: cc-by-4.0,
CC BY-SA 4.0, CC0-1.0, URL creativecommons.org/licenses/... и фраза
public domain целиком). Голое слово by в прозе и любое отрицание — «All rights
reserved by the authors», «NOT licensed under CC BY 4.0», «CC BY does not
apply», «not cc0» — лицензией не считается и в пак не попадает: veto проверяется
до поиска маркеров. Всё остальное попадает в skipped с причиной, а не исчезает
молча.

Закрытые тексты (и CC-BY-NC/CC-BY-ND) в пак не кладутся намеренно: репликация
архива была бы нарушением прав, а цитата без лежащего рядом текста не может быть
проверена по точным смещениям. В пак уезжают только те полные тексты, которые
пришли из --artifacts и разрешены лицензией; метаданные статьи остаются полезны
и без текста.

Ограничения текущей версии: build не проверяет отзывы статей — озеро должно быть
свежим (is_retracted там есть); онтология нужна только для расширения синонимами;
реальные 1–5-тысячные пакеты публикуются как релизные ассеты, а не хранятся в git.
