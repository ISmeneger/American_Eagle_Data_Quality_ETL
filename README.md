# American Eagle — Data Quality & ETL Testing

[![ETL CI](https://github.com/ISmeneger/American_Eagle_Data_Quality_ETL/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ISmeneger/American_Eagle_Data_Quality_ETL/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)

Учебный проект по тестированию ETL на синтетических данных интернет-магазина. Загрузчик получает данные о покупателях, категориях, товарах, остатках, заказах и их позициях из четырёх CSV-файлов и двух JSON-файлов. Этот же пакет можно получить через [локальный REST API](docs/REST_API.md). Тесты проверяют, какие записи попали в PostgreSQL 16 и как отклонённые заказы повлияли на выручку.

**692 теста pytest** · [Запуск без базы](#локальный-запуск) · [Проверки и результаты](#тесты-и-результаты) · [Отчёты CI](#непрерывная-интеграция) · [Коллекция Postman](docs/REST_API.md#postman)

## Два примера проверок

В [сценарии TC-14](data/samples/invalid/TC-14/order_items.json) у одной позиции заказа 1001 нулевое количество и отрицательная цена. Загрузчик отклоняет весь заказ вместе с обеими позициями. Из 24 записей принята 21, отклонены 3, в журнале 4 причины. Единственный оплаченный заказ исключён из расчёта, поэтому выручка пакета равна 0,00 USD.

В [сквозном тесте REST API](tests/integration/test_api.py) количество товара записано как `1e0`. По правилу DQ-003 поле `quantity` требует целого числа в JSON без десятичной точки и экспоненты. Раньше при передаче через API значение превращалось в `1`, и повторная загрузка того же пакета добавляла 99,85 USD к выручке. После [исправления](https://github.com/ISmeneger/American_Eagle_Data_Quality_ETL/commit/9ac4164a46148b747050bc1446066bd1b50eb0bb) оба способа загрузки дают одинаковый результат. Отклонены три записи, выручка пакета равна 0,00 USD.

[Правила качества](docs/DATA_QUALITY_RULES.md) · [Контракт CORE](docs/CORE_LOAD_CONTRACT.md) · [Примеры ошибок](data/samples/invalid/README.md) · [Сверка CORE](sql/checks/03_verify_core_load.sql) · [Контракт MART](docs/MART_CONTRACT.md) · [Сверка MART](sql/checks/04_verify_mart.sql) · [Генерация данных и замеры ETL](docs/GENERATED_DATA.md)

## Как обрабатывается пакет

```mermaid
flowchart TD
    API["Локальный REST API"] -->|Клиент Requests| A["CSV и JSON"]
    A --> B["Проверка структуры"]
    B -->|Ошибка| F["Статус failed"]
    B -->|Успех| C["Запись или сверка RAW · DQ-010"]
    C --> D["Проверки DQ-002–DQ-008"]
    D --> E["Аудит файлов, правил и отклонений"]
    E --> G["Загрузка принятых строк в CORE"]
    G --> H{"Сверка DQ-009"}
    H -->|Совпадение| I["Фиксация транзакции · completed"]
    H -->|Расхождение| J["Откат изменений"]
    J --> F
    I -->|Чтение из CORE| K["Витрины MART"]
```

Команда [core](src/ae_etl/database/core.py) читает пакет один раз. [Преобразование](src/ae_etl/transform/core.py) приводит время к UTC, денежные значения к `Decimal`, а email к нижнему регистру. [Сверка DQ-009](src/ae_etl/database/reconciliation.py) проверяет принятые данные до фиксации транзакции. Новые строки RAW и CORE, результаты проверок и статус `completed` сохраняются вместе. При сбое изменения откатываются, а журнал сохраняет статус `failed` отдельно.

Ключи CORE общие для всех пакетов. Если ключ и значения совпадают, загрузчик использует существующую строку. Конфликт значений по тому же ключу прерывает загрузку. Отклонение записи в новой поставке сохраняет ранее загруженные данные.

Для отдельных этапов доступны команды [raw](src/ae_etl/extract/raw.py) и [quality](src/ae_etl/database/quality.py). Первая сохраняет исходные данные, вторая также выполняет проверки и записывает результаты аудита. Обе оставляют CORE без изменений.

> [!IMPORTANT]
> Это независимый учебный проект для портфолио. Все данные синтетические. Предметная область вдохновлена интернет-магазином American Eagle. Проект не связан с American Eagle Outfitters и не использует внутренние данные, рабочие базы или закрытые процессы компании. Бизнес-правила относятся только к учебной модели.

## Модель данных

[Словарь данных и ER-диаграмма](docs/DATA_DICTIONARY.md) описывают 21 поле в шести таблицах `core`. [Контракт источников](docs/SOURCE_DATA_CONTRACT.md) задаёт формат файлов, правила обработки ошибок и способ сверки сумм заказов.

[Контрольный пакет](data/samples/valid/) содержит 24 записи. В четырёх CSV находятся 3 покупателя, 3 категории, 5 товаров и 6 вариантов товара. Два JSON-файла содержат 3 заказа и 4 позиции.

| Слой | Объекты PostgreSQL | Назначение |
|---|---|---|
| [raw](sql/02_create_raw_tables.sql) | 6 таблиц | Исходные поля CSV в TEXT и объекты JSON. Запись определяется пакетом, файлом и номером строки данных |
| [core](sql/03_create_core_tables.sql) | 6 таблиц | Покупатели, категории, товары, остатки, заказы и позиции с ограничениями целостности |
| [audit](sql/04_create_audit_tables.sql) | 4 таблицы и 1 представление | История запусков, статистика по файлам и правилам, причины отклонения |
| [mart](docs/MART_CONTRACT.md) | 3 представления | Продажи по дням и товарам, история покупок по клиентам |

При повторной обработке пакета сохраняется `batch_id`, а каждая попытка получает отдельный `run_id`. Представление `audit.rejected_records` объединяет причины отклонения одной исходной записи в рамках запуска и показывает их количество.

## Как работает проверка полноты

Функция [missing_mask](src/ae_etl/validation/completeness.py) принимает столбец `pandas.Series` и возвращает булеву маску. Значение `True` указывает на пропуск. В [тесте на синтетических данных](tests/data_quality/test_completeness.py) из четырёх товаров только у товара № 3 отсутствует цена. Тест проверяет идентификатор товара, чтобы обнаружить ошибку даже при верном числе пропусков.

| Значение | Считается пропуском | Правило |
|---|---|---|
| `None`, `NaN`, `pd.NA` | Да | Отсутствующее значение |
| Пустая строка, пробелы, табуляция | Да | После удаления пробельных символов по краям строка пуста |
| `0`, `-1` | Нет | Число присутствует. Формат и диапазон проверяются отдельно по DQ-003 и DQ-004 |
| Строка `"NULL"` | Нет | Интерпретация текстовых обозначений пропусков зависит от формата источника |

## Тесты и результаты

| Каталог | Проверки | Тестов |
|---|---|---:|
| [Data Quality](tests/data_quality/) | Полнота, формат, диапазоны, уникальность, связи, состав и суммы заказов | 333 |
| [Integration](tests/integration/) | PostgreSQL, RAW, CORE, MART, сверка, аудит, повторы, откат, синтетические данные и REST API | 259 |
| [Unit](tests/unit/) | Конфигурация, чтение файлов, генераторы, преобразования и ошибки CLI | 100 |
| **Всего** | Основная регрессия | **692** |

Маркеры pytest могут пересекаться. Покрытие pytest-cov относится к Python-коду в `src/ae_etl`. SQL проверяют интеграционные тесты и скрипты сверки.

Три [теста производительности](tests/integration/benchmark_etl.py) запускаются отдельно. На локальном стенде с PostgreSQL 16.16 в Docker пакет из 1 000 заказов (3 734 строки) загрузился за 5,889 с, повтор занял 5,642 с. Это медианы трёх замеров для каждой фазы. [Методика и результаты для всех объёмов](docs/GENERATED_DATA.md#контрольные-результаты-29-декабря-2026-года).

### Что обнаруживают тесты структуры

В 17 проверках сравниваются типы и владельцы объектов, ещё в 17 — порядок столбцов, типы, длины, точность и допустимость NULL. Для 16 таблиц отдельно проверяются ключи и ограничения. Тесты читают метаданные PostgreSQL и не изменяют данные.

В отдельной тестовой базе изменение `core.products.price` с `NUMERIC(10,2)` на `NUMERIC(11,2)` выявил `test_columns`. Удаление внешнего ключа покупателя из `core.orders` выявил `test_keys`. Проверка числа CHECK и признака валидации не гарантирует правильность каждого условия. Для этого запланированы негативные тесты с данными.

## Локальный запуск

Выполняйте команды в PowerShell из корня репозитория. Для модульных тестов достаточно Python 3.12 и зависимостей проекта.

### 1. Подготовить окружение и запустить тесты без базы

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q tests/unit tests/data_quality
.\.venv\Scripts\python.exe -m pytest -q tests/integration/test_api.py -m "not e2e"
```

Первая команда pytest запускает 433 теста модулей и качества данных. Вторая запускает 38 проверок API и исключает три сквозных сценария с PostgreSQL. Тесты сами запускают локальный HTTP-сервер. Все эти проверки входят в основную регрессию.

### 2. Запустить PostgreSQL 16

Запустите Docker Desktop с поддержкой Docker Compose. При первой настройке создайте локальный файл из [шаблона](.env.example).

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Перед первой инициализацией базы задайте уникальный пароль в `POSTGRES_PASSWORD` в файле `.env`. Для существующей базы используйте действующие учётные данные. В Git добавляйте только шаблон без пароля.

[Конфигурация Compose](docker-compose.yml) публикует PostgreSQL на `127.0.0.1:5433`. Внутри контейнера сервер слушает порт `5432`. Для интеграционных тестов оставьте имя базы `ae_data_quality` и пользователя `ae_etl_user`.

```powershell
docker compose config --quiet
docker compose up -d --wait
docker compose ps
```

Дождитесь статуса `healthy` у контейнера `ae-etl-postgres`.

### 3. Создать схемы, таблицы и представления

Используйте локальный тестовый сервер. [Тесты повторной загрузки](tests/integration/test_core_replay.py) создают из `template0` отдельные базы вида `ae_dq010_<uuid>` и удаляют их после проверки. [Тесты MART](tests/integration/test_mart.py) читают установленные витрины в транзакции только для чтения. Для изменения данных и имитации дефектов они создают и удаляют отдельные базы `ae_mart_<uuid>`. Роли нужно право создавать базы данных (`CREATEDB`).

Для новой базы выполните семь скриптов по порядку. Если скрипты 01–04 уже применены, достаточно выполнить 05–07. Повторный запуск пропускает существующие таблицы и не исправляет расхождения в их структуре.

```powershell
$scripts = @(
    'sql/01_create_schemas.sql'
    'sql/02_create_raw_tables.sql'
    'sql/03_create_core_tables.sql'
    'sql/04_create_audit_tables.sql'
    'sql/05_create_daily_sales.sql'
    'sql/06_create_product_sales.sql'
    'sql/07_create_customer_summary.sql'
)
foreach ($script in $scripts) {
    $sql = Get-Content -LiteralPath $script -Raw -Encoding UTF8 -ErrorAction Stop
    $sql | docker compose exec -T postgres psql -X -v ON_ERROR_STOP=1 -U ae_etl_user -d ae_data_quality -f -
    if ($LASTEXITCODE -ne 0) { throw "Failed to apply $script" }
}
.\.venv\Scripts\python.exe -m pytest -q -m integration
```

Ожидаемый результат — 259 успешных проверок. [Модуль подключения](src/ae_etl/database/connection.py) использует SQLAlchemy и Psycopg.

### 4. Запустить основную регрессию и проверить код

```powershell
.\.venv\Scripts\python.exe -m pytest -v --cov --cov-report=term-missing --alluredir=allure-results --clean-alluredir
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m ruff format --check src tests
```

Для выборочного запуска укажите маркер, например `.\.venv\Scripts\python.exe -m pytest -q -m smoke`. Маркеры `smoke`, `negative`, `schema` и `dq` могут пересекаться. Для полного прогона используйте отдельную тестовую базу. Интеграционные тесты загрузчика выполняют операции записи.

### 5. Открыть отчёт Allure

Для просмотра HTML-отчёта понадобятся Java и Allure CLI в PATH. Локальный запуск проверен с Java 23 и Allure CLI 2.33.0. Команда pytest выше очищает предыдущие результаты Allure и записывает результаты нового прогона.

```powershell
allure generate allure-results --clean -o allure-report
allure open allure-report
```

В **Suites → tests.integration → test_mart** доступны 29 проверок. В тесте **Swapped product revenues** откройте вложение `CORE to MART`. Сверка находит две ошибочные строки при неизменной общей выручке 99,85 USD. Тест проходит, когда сверка возвращает `FAILED` для товарной витрины.

В **Suites → tests.integration → test_quality_audit** доступны 24 проверки. Для демонстрации откройте раздел **Test body** у следующих тестов.

- **TC-14** показывает сводку по шести файлам, три отклонённые записи и сравнение четырёх причин с ожидаемыми.
- **Concurrent retries** показывает два разных `run_id`. Одна попытка добавляет 24 строки, другая — 0. Порядок попыток во вложении может меняться.
- **Roll back RAW** проверяет последствия ошибки PostgreSQL после записи итогов и успешную повторную загрузку.

В [test_money](tests/data_quality/test_validity.py) параметр `value_type` различает строку `"1"` и целое число `1` в истории Allure. При проверке одного чистого прогона без повторов число уникальных идентификаторов должно совпадать с числом тестов.

### 6. Загрузить контрольный пакет дважды

В терминале PowerShell из корня проекта выполните команды ниже. Если сервер Allure занимает терминал, откройте новую вкладку.

```powershell
$env:PYTHONPATH = "$PWD\src"
$batchId = 'c28e3e91-5744-4083-9668-76825ec9f201'
.\.venv\Scripts\python.exe -m ae_etl.extract.raw --batch-id $batchId
.\.venv\Scripts\python.exe -m ae_etl.extract.raw --batch-id $batchId
```

[Модуль чтения](src/ae_etl/extract/reader.py) проверяет структуру файлов. [Загрузчик](src/ae_etl/extract/raw.py) по умолчанию читает `data/samples/valid`. Для другой поставки укажите каталог через `--source` и новый UUID через `--batch-id`.

| Состояние пакета | Вывод |
|---|---|
| Первая загрузка с новым UUID | `verified=24 inserted=24` |
| Повтор без изменений | `verified=24 inserted=0` |

Если пакет уже загружен, обе команды покажут ноль вставок. Повтор с изменёнными записями под тем же идентификатором приводит к `BatchConflict`. [Журнал запусков](src/ae_etl/database/audit.py) фиксирует каждую попытку отдельно. При ошибке транзакция загрузки откатывается. Если база недоступна и записать ошибку невозможно, статус может остаться `running`.

### 7. Проверить RAW в PostgreSQL

Откройте [SQL-скрипт](sql/checks/01_verify_raw_sample.sql) в DBeaver и выполняйте запросы по очереди или запустите весь файл через PowerShell.

```powershell
Get-Content -Raw -Encoding UTF8 .\sql\checks\01_verify_raw_sample.sql |
    docker compose exec -T postgres psql -X -v ON_ERROR_STOP=1 -U ae_etl_user -d ae_data_quality -f -
```

Скрипт только читает данные. Он рассчитан на UUID из шага 6. Для другой копии контрольного пакета замените UUID во всём скрипте. Проверьте разные `run_id` со статусом `completed`, шесть строк `PASSED` по таблицам, три по заказам и одну по итогам. Обратите внимание на неактивный товар и два SKU с нулевым остатком. Значение `FAILED` в результате сверки требует разбора даже при успешном завершении psql.

### 8. Запустить аудит качества и воспроизвести TC-14

Выполните из корня проекта в PowerShell. Для контрольного пакета используется тот же идентификатор, что и в шаге 6. Для TC-14 создаётся отдельный временный каталог с копиями всех шести файлов.

```powershell
$env:PYTHONPATH = "$PWD\src"
$batchId = 'c28e3e91-5744-4083-9668-76825ec9f201'
.\.venv\Scripts\python.exe -m ae_etl.database.quality --batch-id $batchId

$tc14Path = Join-Path $env:TEMP "AE_ETL_TC14_$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $tc14Path -ErrorAction Stop | Out-Null
Copy-Item -Path '.\data\samples\valid\*' -Destination $tc14Path -ErrorAction Stop
Copy-Item -LiteralPath '.\data\samples\invalid\TC-14\order_items.json' -Destination $tc14Path -Force -ErrorAction Stop
$tc14BatchId = [guid]::NewGuid().ToString()
1..2 | ForEach-Object {
    .\.venv\Scripts\python.exe -m ae_etl.database.quality --batch-id $tc14BatchId --source $tc14Path
    if ($LASTEXITCODE -ne 0) { throw "TC-14 failed" }
}
```

| Пакет | Принято | Отклонено | Причин | Сумма принятых заказов, USD | Выручка, USD |
|---|---:|---:|---:|---:|---:|
| Контрольный | 24 | 0 | 0 | 244,75 | 99,85 |
| TC-14, обе попытки | 21 | 3 | 4 | 144,90 | 0,00 |

У второй позиции заказа 1001 количество равно нулю и цена отрицательна. Две ошибки DQ-004 относятся к одной записи. По DQ-007 отклоняются заголовок заказа и первая позиция. Для нового пакета TC-14 ожидаются `inserted=24` и затем `inserted=0` при разных `run_id`.

### 9. Сверить результаты в PostgreSQL

```powershell
Get-Content -Raw -Encoding UTF8 .\sql\checks\02_verify_quality_audit.sql |
    docker compose exec -T postgres psql -X -v ON_ERROR_STOP=1 -U ae_etl_user -d ae_data_quality -f -
```

Первый запрос выводит шесть строк на завершённый запуск проверки качества. Ожидаются 31 итог по сочетаниям файла и правила и `audit_balance = PASSED` для каждого файла. Это подтверждает согласованность счётчиков даже при наличии отклонений. Второй запрос показывает причины. Для проверки одной попытки подставьте её `run_id` в оба закомментированных фильтра и снимите комментарии. Запуски только RAW в эту выборку не входят.

### 10. Загрузить CORE и проверить повтор

Команду можно запускать сразу после настройки базы. Предварительно выполнять шаги 6–9 не требуется.

```powershell
$env:PYTHONPATH = "$PWD\src"
$coreBatch = [guid]::NewGuid().ToString()
.\.venv\Scripts\python.exe -m ae_etl.database.core --batch-id $coreBatch
if ($LASTEXITCODE -ne 0) { throw "CORE load failed" }
.\.venv\Scripts\python.exe -m ae_etl.database.core --batch-id $coreBatch
```

Ожидаемые результаты для изначально пустой CORE при последовательном выполнении сценариев приведены ниже. Для TC-14 подготовьте отдельный каталог с шестью файлами по [инструкции в разделе 8 контракта CORE](docs/CORE_LOAD_CONTRACT.md) и передайте его через `--source` с новым `--batch-id`.

| Сценарий | Вставлено в RAW | Вставлено в CORE | Использовано повторно в CORE | Сумма заказов, USD | Выручка, USD |
|---|---:|---:|---:|---:|---:|
| TC-01 · контрольный пакет | 24 | 24 | 0 | 244,75 | 99,85 |
| TC-16 · повтор TC-01 с тем же batch_id | 0 | 0 | 24 | 244,75 | 99,85 |
| TC-14 · новый пакет с ошибками | 24 | 0 | 21 | 144,90 | 0,00 |

В DBeaver откройте копию [SQL-проверки CORE](sql/checks/03_verify_core_load.sql), замените нулевой UUID на `run_id` нужного запуска команды `core` и выполните запрос целиком. Ожидаются шесть строк `PASSED`, по каждой `differences = 0` и `bad_totals = 0`. Итоги заказов повторяются в каждой строке, их учитывают один раз.

Для TC-14 сверка охватывает заказы 1002 и 1003. Заказ 1001 из TC-01 остаётся в CORE. Поэтому запрос по всей CORE по-прежнему показывает выручку 99,85 USD, а по принятым заказам TC-14 — 0,00 USD.

### 11. Сверить витрины MART с CORE

Выполните [запрос целиком](sql/checks/04_verify_mart.sql) в DBeaver или запустите его из PowerShell. Параметры `run_id` и `batch_id` не нужны. Представления читают текущее состояние CORE при каждом запросе.

```powershell
Get-Content -Raw -Encoding UTF8 .\sql\checks\04_verify_mart.sql |
    docker compose exec -T postgres psql -X -v ON_ERROR_STOP=1 -U ae_etl_user -d ae_data_quality -f -
.\.venv\Scripts\python.exe -m pytest tests/integration/test_mart.py -v
```

После TC-01 в изначально пустой CORE ожидаются следующие результаты. Повтор TC-01 и последующая загрузка TC-14 их сохраняют.

| Витрина | Строк | Контрольные значения |
|---|---:|---|
| [daily_sales](sql/05_create_daily_sales.sql) | 1 | 1 октября 2026 года по UTC, 1 оплаченный заказ, 3 единицы, выручка и средний чек 99,85 USD |
| [product_sales](sql/06_create_product_sales.sql) | 2 | 49,95 и 49,90 USD. Каждый товар принёс 100% выручки своей категории |
| [customer_summary](sql/07_create_customer_summary.sql) | 3 | Клиент 1 потратил 99,85 USD. У клиентов 2 и 3 расходы равны нулю, средний чек и дата последней покупки равны `NULL` |

Для всех трёх витрин ожидаются `PASSED`, `differences = 0` и `paid_without_items = 0`. При расхождении поле `example` показывает пример с ключом и значениями. Если у оплаченного заказа нет позиций, проверьте `first_incomplete_order`. Успешное выполнение запроса в psql само по себе не гарантирует `PASSED`.

[Интеграционные тесты](tests/integration/test_mart.py) независимо рассчитывают показатели на Python с помощью `Decimal`. Они проверяют округление, границы суток по UTC, нулевую стоимость, повторы загрузки и откат транзакции.

### 12. Проверить загрузку синтетических данных

[Генераторы](docs/GENERATED_DATA.md) создают корректную поставку и семь вариантов с ошибками. Для проверки полного пути от файлов до MART выполните команду в тестовом окружении с правом `CREATEDB`.

```powershell
.\.venv\Scripts\python.exe -m pytest -v tests/integration/test_generated_etl.py
```

Сквозные тесты используют временные базы `ae_generated_<uuid>`, замеры производительности — `ae_perf_<uuid>`. Для замеров используйте [отдельный запуск без покрытия](docs/GENERATED_DATA.md#время-первой-и-повторной-загрузки).

### 13. Получить данные через локальный REST API

[Сервер](src/ae_etl/local_api.py) публикует шесть коллекций из одного снимка. [Клиент Requests](src/ae_etl/extract/api.py) собирает страницы в пакет для существующего загрузчика. В [контракте API](docs/REST_API.md) приведены пример ответа, команды запуска и ожидаемая выручка.

[Коллекция Postman](postman/AE_ETL_v1.postman_collection.json) проверяет контрольную поставку за 14 запросов. [Инструкция по запуску](docs/REST_API.md#postman) описывает порядок запросов и ожидаемые ответы. Все 42 проверки Postman выполняются отдельно от 692 тестов pytest.

Для запуска полного набора API-тестов (41 сценарий) нужен тестовый PostgreSQL с правом `CREATEDB`. Тесты запускают HTTP-сервер самостоятельно. Три сквозных сценария используют временные базы `ae_api_<uuid>`.

```powershell
.\.venv\Scripts\python.exe -m pytest -v tests/integration/test_api.py
```

### 14. Завершить работу и возобновить её

Остановите сервер отчёта сочетанием Ctrl+C. Для остановки базы с сохранением данных в томе `postgres_data` выполните `docker compose stop`. При следующем запуске выполните `docker compose up -d --wait`. Для уже созданных схем повторная инициализация не требуется.

## Контрольный сценарий RAW — сверка выручки

В [orders.json](data/samples/valid/orders.json) добавлена контрольная сумма заказа `declared_total`. Она остаётся в `raw`. SQL-проверка DQ-008 сравнивает её с суммой `quantity × unit_price` по позициям каждого заказа. День отчёта определяется по времени создания заказа в UTC.

Исходный пример взят из [тестового набора American Eagle SQL QA](https://github.com/ISmeneger/American_Eagle_SQL_QA/blob/main/sql/02_seed.sql). В нём три заказа и четыре товарные позиции.

По правилам первой версии проекта в выручку входят только оплаченные заказы (`paid`). Стоимость каждой позиции рассчитывается по цене на момент заказа. Последующие изменения цены в каталоге не должны влиять на историю продаж.

| Заказ | Статус | Расчёт стоимости позиций, USD | Сумма заказа, USD | Вклад в выручку, USD |
|---|---|---|---:|---:|
| 1001 | `paid` | 1 × 49,95 + 2 × 24,95 | 99,85 | 99,85 |
| 1002 | `placed` | 1 × 69,95 | 69,95 | 0,00 |
| 1003 | `cancelled` | 1 × 74,95 | 74,95 | 0,00 |
| **Итого** | | | **244,75** | **99,85** |

**Результат в RAW** — по каждому из трёх заказов разница между заявленной суммой и суммой позиций равна нулю. Выручка за период составляет **99,85 USD**.

Если при расчёте выручки пропустить фильтр по статусу, отчёт покажет 244,75 USD. Завышение на **144,90 USD** останется незамеченным при проверке количества строк. Чтобы обнаружить ошибку, тест должен независимо сверить состав оплаченных заказов и итоговую сумму.

## Непрерывная интеграция

[ETL CI](.github/workflows/ci.yml) запускается при отправке изменений в `main` и для pull request в эту ветку. Для ручного запуска откройте [Actions → ETL CI](https://github.com/ISmeneger/American_Eagle_Data_Quality_ETL/actions/workflows/ci.yml) и выберите **Run workflow**.

Каждый запуск получает отдельный PostgreSQL 16. Задание проверяет код и форматирование через Ruff, выполняет SQL-скрипты 01–07 по порядку и запускает основную регрессию на Python 3.12. Порог покрытия строк и ветвей Python-кода в `src/ae_etl` составляет 100 %. Замеры производительности и коллекцию Postman запускают отдельно. Локальный файл `.env` для CI не нужен.

В разделе **Artifacts** на странице запуска скачайте `etl-results-<run_id>-<run_attempt>` и распакуйте архив. Откройте `allure-report/index.html` в браузере. В архив также входят исходные результаты Allure, `coverage.xml` и `junit.xml`. Срок хранения — 14 дней. Если тесты завершатся с ошибкой, workflow сохранит доступные результаты. Для формирования HTML нужен хотя бы один результат Allure.

## Технологии проекта

| Задача | Инструменты |
|---|---|
| Язык и локальное окружение | Python 3.12, venv, PyCharm |
| Обработка и генерация данных | pandas, NumPy, Faker |
| Получение данных из API | Requests |
| Проверка HTTP-контракта | Postman Collection Runner |
| Хранение и проверка данных | PostgreSQL 16, SQL, SQLAlchemy, Psycopg, DBeaver |
| Автоматизация тестов и отчётность | pytest, pytest-cov, Allure Report |
| Воспроизводимое окружение | Docker, Docker Compose |
| Проверка кода и непрерывная интеграция | Ruff, GitHub Actions |

## Связанные проекты American Eagle

| Репозиторий | Направление |
|---|---|
| [SQL QA](https://github.com/ISmeneger/American_Eagle_SQL_QA) | Модель интернет-магазина, синтетические данные и проверки PostgreSQL |
| [Python Automation](https://github.com/ISmeneger/American_Eagle_python_automation) | Автоматизация тестирования UI и API на Python |
| [Java Automation](https://github.com/ISmeneger/American_Eagle_java_automation) | Автоматизация тестирования UI и API на Java |
| [QA Test Documentation](https://github.com/ISmeneger/QA_Test_Documentation) | Ручное тестирование, тест-дизайн и трассировка требований |
| [Postman API Testing](https://github.com/ISmeneger/American_Eagle_Postman_API_Tests) | Проверка REST API и сценариев работы с корзиной |

## Автор

[Илья Сидорычев](https://github.com/ISmeneger) · Автоматизация тестирования и контроль качества данных
