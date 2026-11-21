FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY . .

EXPOSE 8000

# Перед стартом: создать таблицы и, если БД пуста, загрузить data/seed/*.csv (иначе анализ вернёт 503).
# Для сохранности данных смонтируйте том и задайте DATABASE_URL=sqlite+aiosqlite:////data/skillsync.db
CMD ["sh", "-c", "python -m scripts.seed if-empty && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
