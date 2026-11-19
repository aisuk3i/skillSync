# SkillSync AI — Backend

Сервис принимает PDF-силлабус студента и сравнивает его с реальным рынком труда Казахстана. В ответ он выдаёт отчёт: каких навыков не хватает, что учить в первую очередь и где это учить бесплатно.

**Стек:** Python 3.9+, FastAPI, Pydantic v2, SQLite (SQLAlchemy async), OpenAI API, PyMuPDF.

## Что возвращает анализ

`POST /api/analyze` возвращает один JSON-отчёт из 6 частей:

| Часть | Что внутри |
|---|---|
| `syllabus_xray` | Темы курса, которые совпадают с рынком, устарели или отсутствуют (blind spots) |
| `roi_roadmap` | Пошаговый план: навык, сколько часов, насколько растёт соответствие рынку, бесплатные ресурсы |
| `market_pulse` | Число вакансий, средняя зарплата (KZT), топ навыков, живые вакансии |
| `bridge_project` | Пет-проект, который связывает учебные знания с навыками рынка |
| `resume_bullets` | Строки для резюме в формате XYZ на основе учебной деятельности |
| `base_match_score` / `potential_match_score` | Соответствие рынку сейчас и после прохождения роадмапа |

Данные рынка берутся только из БД. Mock-данных и запасных «снимков рынка» нет: если БД пустая, API честно отвечает `503`.

## Быстрый старт

```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt

cp .env.example .env            # впишите OPENAI_API_KEY
./venv/bin/python -m scripts.data_tool init   # создать таблицы (необязательно: создаются и при старте)

./venv/bin/uvicorn app.main:app --reload --port 8000
```

После запуска документация Swagger открывается по адресу http://localhost:8000/docs

## Загрузка данных рынка

Без данных анализ не работает. Данные готовит дата-инженер: форматы, источники и критерии приёмки описаны в [docs/DATA_ENGINEER_BRIEF.md](docs/DATA_ENGINEER_BRIEF.md), шаблоны файлов лежат в [data_templates/](data_templates/).

```bash
# положите файлы в data/in/ (папка игнорируется гитом)
./venv/bin/python -m scripts.data_tool import \
    --vacancies data/in/vacancies.csv \
    --resources data/in/free_resources.csv \
    --aliases   data/in/skill_aliases.csv \
    --stoplist  data/in/skill_stoplist.txt

./venv/bin/python -m scripts.data_tool check     # готово ли для анализа (код выхода 1, если нет)
./venv/bin/python -m scripts.data_tool refresh   # пересчитать агрегаты навыков
```

Невалидные строки не ломают загрузку: они пропускаются и сохраняются в `<файл>.rejected.csv` с указанием причины.

## API

| Метод | Путь | Описание |
|---|---|---|
| `GET` | `/health` | Проверка, что сервис жив |
| `GET` | `/api/market/status` | Какие роли и регионы загружены в БД и настроен ли LLM |
| `POST` | `/api/analyze` | Анализ силлабуса (multipart/form-data) |

Параметры `/api/analyze`:
- `file`: PDF-файл до 10 МБ (обязательный);
- `target_role`: `backend` | `frontend` | `data_analyst` (по умолчанию `backend`);
- `region_mode`: `local` (рынок Казахстана) | `remote` (по умолчанию `local`).

```bash
curl -X POST http://localhost:8000/api/analyze \
  -F "file=@syllabus.pdf" -F "target_role=backend" -F "region_mode=local"
```

Повторный запрос с тем же PDF при тех же данных рынка отдаётся из кэша (`cache.json`, ключ SHA-256).

### Коды ошибок

| Код | `error_code` | Когда |
|---|---|---|
| 400 | `INVALID_FILE_TYPE`, `FILE_TOO_LARGE`, `UNREADABLE_PDF` | Файл не PDF, больше 10 МБ или текст не извлекается |
| 422 | `BAD_INPUT` | Неверные параметры запроса |
| 500 | `AI_NOT_CONFIGURED` | Не задан `OPENAI_API_KEY` |
| 502 | `AI_ENGINE_ERROR` | OpenAI недоступен или вернул невалидный ответ после всех ретраев |
| 503 | `MARKET_DATA_UNAVAILABLE` | В БД нет данных для выбранной роли и региона |

## Настройки (`.env`)

Обязательная только `OPENAI_API_KEY`. Остальные переменные (модель, резервная модель, таймауты, `DATABASE_URL` и т.д.) перечислены с комментариями в [.env.example](.env.example).

## Структура проекта

```
app/
  main.py                 # FastAPI: роуты, обработка ошибок, кэш
  config.py, schemas.py   # настройки и Pydantic-схемы ответа
  database/               # schema.py (таблицы), db_repository.py (запросы)
  services/
    pdf_parser.py         # извлечение текста из PDF
    ai_engine.py          # адаптер AI-движка -> AnalyzeResponse
    ai/                   # LLM-движок: промпты, валидация, ROI, проверка ссылок
scripts/data_tool.py      # загрузка и проверка данных: init | import | refresh | check
data_templates/           # шаблоны CSV для дата-инженера
docs/                     # BACKEND_GUIDE.md (как всё устроено), бриф для дата-инженера
tests/
```

## Тесты

```bash
./venv/bin/python -m unittest tests.test_ai_engine tests.test_data_tool -v
```

Тесты не ходят в OpenAI: LLM и HTTP подменяются моками.

## Docker

```bash
docker build -t skillsync-backend .
docker run -p 8000:8000 --env-file .env \
  -v "$(pwd)/skillsync.db:/app/skillsync.db" skillsync-backend
```

`.env` и БД не попадают в образ (см. `.dockerignore`): ключ передаётся через `--env-file`, база монтируется томом.
