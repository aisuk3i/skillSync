# SkillSync AI — Backend

Сервис принимает PDF-силлабус студента и сравнивает его с реальным рынком труда Казахстана. В ответ он выдаёт отчёт: каких навыков не хватает, что учить в первую очередь и где это учить бесплатно.

**Стек:** Python 3.9+, FastAPI, Pydantic v2, SQLite (SQLAlchemy async), OpenAI API, PyMuPDF.

## Что возвращает анализ

`POST /api/analyze` возвращает один JSON-отчёт из 6 частей:

| Часть                                        | Что внутри                                                                                    |
| -------------------------------------------- | --------------------------------------------------------------------------------------------- |
| `syllabus_xray`                              | Темы курса, которые совпадают с рынком, устарели или отсутствуют (blind spots)                |
| `roi_roadmap`                                | Пошаговый план: навык, сколько часов, насколько растёт соответствие рынку, бесплатные ресурсы |
| `market_pulse`                               | Число вакансий, средняя зарплата (KZT), топ навыков, живые вакансии                           |
| `bridge_project`                             | Пет-проект, который связывает учебные знания с навыками рынка                                 |
| `resume_bullets`                             | Строки для резюме в формате XYZ на основе учебной деятельности                                |
| `base_match_score` / `potential_match_score` | Соответствие рынку сейчас и после прохождения роадмапа                                        |

Данные рынка — реальные вакансии, которые загружает дата-инженер (готовый `vacancies.csv`). Есть и автоматический режим (`HH_ENABLED=true`, по умолчанию выключен): бэкенд сам подтягивает вакансии hh.kz в момент анализа, если по профессии данных нет или они старше 24 ч, и кэширует их в БД. Mock-данных нет: если данных нет совсем, API честно отвечает `503`.

## Быстрый старт

```bash
python3 -m venv venv
./venv/bin/python -m scripts.data_tool init

cp .env.example .env            # впишите OPENAI_API_KEY
./venv/bin/python -m scripts.data_tool init   # создать таблицы (необязательно: создаются и при старте)

./venv/bin/uvicorn app.main:app --reload --port 8000
```

После запуска документация Swagger открывается по адресу http://localhost:8000/docs

## Загрузка данных рынка

Данные готовит дата-инженер: вакансии, каталог профессий (сфера → профессия), словари навыков и бесплатные ресурсы. Форматы, настройка hh и критерии приёмки описаны в [docs/DATA_ENGINEER_BRIEF.md](docs/DATA_ENGINEER_BRIEF.md), шаблоны лежат в [data_templates/](data_templates/).

```bash
# входные файлы — в data/in/ (папка игнорируется гитом);
# словари навыков data/skill_aliases.csv и data/skill_stoplist.txt подхватываются сами
./venv/bin/python -m scripts.data_tool import \
    --professions data/in/professions.csv \
    --vacancies   data/in/vacancies.csv --sync-source \
    --resources   data/in/free_resources.csv

./venv/bin/python -m scripts.data_tool check     # готово ли для анализа (код выхода 1, если нет)

# если hh API пускает: разовый прогрев нашим парсером (сервер сам в hh при этом не ходит)
HH_ENABLED=true ./venv/bin/python -m scripts.data_tool warm
```

Невалидные строки не ломают загрузку: они пропускаются и сохраняются в `<файл>.rejected.csv` с указанием причины.

## API

| Метод  | Путь                 | Описание                                                                              |
| ------ | -------------------- | ------------------------------------------------------------------------------------- |
| `GET`  | `/health`            | Проверка, что сервис жив                                                              |
| `GET`  | `/api/professions`   | Каталог «сфера → профессия» для выбора на фронтенде, с готовностью данных по регионам |
| `GET`  | `/api/market/status` | Какие данные есть в БД, состояние снимков hh, настроен ли LLM                         |
| `POST` | `/api/analyze`       | Анализ силлабуса (multipart/form-data)                                                |

Параметры `/api/analyze`:

- `file`: PDF-файл до 10 МБ (обязательный);
- `target_role`: `slug` из `/api/professions` или название профессии на ru/kk/en, опечатки допустимы (по умолчанию `backend`);
- `region_mode`: `local` (рынок Казахстана) | `remote` (по умолчанию `local`).

```bash
curl -X POST http://localhost:8000/api/analyze \
  -F "file=@syllabus.pdf" -F "target_role=backend" -F "region_mode=local"
```

При `HH_ENABLED=true` первый анализ «холодной» профессии ждёт парсинга hh (примерно 20–30 с сверх времени LLM), следующие сутки данные берутся из БД. Повторный запрос с тем же PDF при тех же данных рынка отдаётся из кэша (`cache.json`, ключ SHA-256).

### Коды ошибок

| Код | `error_code`                                            | Когда                                                                                                   |
| --- | ------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| 400 | `INVALID_FILE_TYPE`, `FILE_TOO_LARGE`, `UNREADABLE_PDF` | Файл не PDF, больше 10 МБ или текст не извлекается                                                      |
| 422 | `BAD_INPUT`                                             | Неверные параметры запроса или неизвестная профессия                                                    |
| 500 | `AI_NOT_CONFIGURED`                                     | Не задан `OPENAI_API_KEY`                                                                               |
| 502 | `AI_ENGINE_ERROR`                                       | OpenAI недоступен или вернул невалидный ответ после всех ретраев                                        |
| 503 | `MARKET_DATA_UNAVAILABLE`                               | В БД нет данных для выбранной профессии и региона (если hh при этом недоступен, в тексте будет причина) |

## Настройки (`.env`)

Обязательная только `OPENAI_API_KEY`. Живой парсинг hh по умолчанию выключен; включается `HH_ENABLED=true`, для него задаются `HH_USER_AGENT` и, если hh требует, `HH_API_TOKEN`. Остальные переменные (модель, таймауты, TTL снимков, лимиты hh, `DATABASE_URL` и т.д.) перечислены с комментариями в [.env.example](.env.example).

## Структура проекта

```
app/
  main.py                 # FastAPI: роуты, обработка ошибок, кэш
  config.py, schemas.py   # настройки и Pydantic-схемы ответа
  database/               # schema.py (таблицы), ingest.py (загрузка), db_repository.py (запросы)
  services/
    pdf_parser.py         # извлечение текста из PDF
    ai_engine.py          # адаптер AI-движка -> AnalyzeResponse
    ai/                   # LLM-движок: промпты, валидация, ROI, проверка ссылок
    market/               # живой парсинг hh.kz: клиент hh, свежесть снимков (TTL, lock, fallback на БД)
scripts/data_tool.py      # загрузка и проверка данных: init | import | warm | refresh | check
data_templates/           # шаблоны CSV для дата-инженера
docs/                     # BACKEND_GUIDE.md (как всё устроено), бриф для дата-инженера
tests/
```

## Тесты

```bash
./venv/bin/python -m unittest tests.test_ai_engine tests.test_data_tool tests.test_market -v
```

Тесты не ходят ни в OpenAI, ни в hh: LLM и HTTP подменяются моками.

## Docker и деплой

```bash
docker build -t skillsync-backend .
docker run -d -p 8000:8000 \
  -e OPENAI_API_KEY=sk-... \
  -e DATABASE_URL=sqlite+aiosqlite:////data/skillsync.db \
  -v skillsync-data:/data skillsync-backend
```

Сайт откроется на `http://<сервер>:8000/`, фронтенд (`frontend/`) раздаётся тем же сервером.

**Данные.** Файл БД в git не хранится. При старте контейнер выполняет `python -m scripts.seed if-empty`: создаёт таблицы и, если вакансий нет, загружает стартовые данные из `data/seed/*.csv` (6 профессий, ~280 вакансий hh.kz). Непустую БД скрипт не трогает. Поэтому свежий сервер сразу готов к анализу и не зависит от капчи hh.

- Обновить стартовые данные из своей рабочей БД: `python -m scripts.seed export`, затем закоммитить `data/seed/`.
- Освежить данные на сервере: `docker exec <контейнер> python -m scripts.data_tool warm` (hh может вернуть капчу).
- Том `/data` нужен, чтобы БД переживала пересоздание контейнера. Без него при каждом деплое снова загрузится seed. Кэш анализа (`cache.json`) в томе не лежит и сбрасывается.
- `.env` и БД не попадают в образ (см. `.dockerignore`). Ключ OpenAI передавайте переменной окружения хостинга. Платформа может задать `PORT`, он учитывается.
- Запускайте один воркер. Авторизации нет: любой, знающий адрес, может запускать анализы за ваш ключ и вызвать `DELETE /api/cache`.
