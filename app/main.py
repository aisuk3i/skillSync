"""FastAPI entrypoint for SkillSync AI (Backend Part 2)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.database.db_repository import engine, fetch_market_pulse, list_professions, market_status, resolve_role
from app.database.schema import init_db
from app.exceptions import MarketDataUnavailableError, SkillSyncPDFError
from app.schemas import AnalyzeResponse, MarketPulse
from app.services.ai.config import get_settings as get_ai_settings
from app.services.ai.prompts import PROMPT_VERSION
from app.services.ai_engine import AIConfigError, AIEngineError, generate_ai_analysis
from app.services.market import ensure_fresh
from app.services.pdf_parser import validate_and_extract_pdf_text

# Настройка структурированного логирования производительности
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger("skillsync.api")

@asynccontextmanager
async def lifespan(_: FastAPI):
    """Создаёт недостающие таблицы: пустая БД — штатная ситуация (ответ 503), а не «no such table»."""
    try:
        await init_db(engine)
    except Exception as exc:  # noqa: BLE001 — БД может быть временно недоступна, API должен подняться
        logger.error("Не удалось инициализировать БД: %s", exc)
    yield


app = FastAPI(
    lifespan=lifespan,
    title="SkillSync AI Backend",
    description=(
        "Инфраструктурное API хакатон-проекта SkillSync AI: парсинг PDF-силлабусов, "
        "аналитика рынка труда (живой парсинг hh.kz с кэшем в SQL-БД или ручная загрузка), "
        "SHA-256 кэширование и ИИ-анализ 6 фич."
    ),
    version="1.0.0",
)

# Разрешаем CORS для бесшовной интеграции с фронтендом на хакатоне
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

CACHE_PATH = Path(settings.cache_file_path)


@app.exception_handler(SkillSyncPDFError)
async def pdf_exception_handler(request: Request, exc: SkillSyncPDFError) -> JSONResponse:
    """Глобальный обработчик ошибок валидации и чтения PDF (HTTP 400)."""
    logger.warning(
        "Ошибка валидации PDF [%s] при запросе %s: %s",
        exc.error_code,
        request.url.path,
        exc.message,
    )
    return JSONResponse(
        status_code=400,
        content={
            "detail": exc.message,
            "error_code": exc.error_code,
        },
    )

@app.exception_handler(AIConfigError)
async def ai_config_exception_handler(request: Request, exc: AIConfigError) -> JSONResponse:
    logger.error("AI Engine не настроен: %s", exc)
    return JSONResponse(status_code=500, content={"detail": str(exc), "error_code": "AI_NOT_CONFIGURED"})


@app.exception_handler(AIEngineError)
async def ai_exception_handler(request: Request, exc: AIEngineError) -> JSONResponse:
    logger.error("AI Engine failed: %s", exc)
    return JSONResponse(status_code=502, content={"detail": "AI-сервис временно недоступен", "error_code": "AI_ENGINE_ERROR"})


@app.exception_handler(MarketDataUnavailableError)
async def market_data_exception_handler(request: Request, exc: MarketDataUnavailableError) -> JSONResponse:
    logger.error("Данные рынка недоступны: %s", exc.message)
    return JSONResponse(status_code=503, content={"detail": exc.message, "error_code": exc.error_code})


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc), "error_code": "BAD_INPUT"})


def _compute_cache_key(file_bytes: bytes, market_pulse: MarketPulse, region_mode: str) -> str:
    """Детерминированный SHA-256 ключ кэша.

    Входит всё, что влияет на результат: файл, РЕАЛЬНАЯ роль и регион, срез рынка из БД
    (обновили вакансии — ключ меняется), провайдер/модель LLM и версия промптов."""
    ai = get_ai_settings()
    hasher = hashlib.sha256()
    hasher.update(file_bytes)
    for part in (
        market_pulse.target_role.strip().lower(),
        region_mode.strip().lower(),
        market_pulse.model_dump_json(),
        f"{ai.provider}:{ai.openai_model}:{PROMPT_VERSION}",
    ):
        hasher.update(b"::")
        hasher.update(part.encode("utf-8"))
    return hasher.hexdigest()


def _read_from_cache(cache_key: str) -> AnalyzeResponse | None:
    """Читает и валидирует закэшированный ответ из локального cache.json."""
    if not CACHE_PATH.exists():
        return None
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            cache_store: dict = json.load(f)
        cached_payload = cache_store.get(cache_key)
        if cached_payload is None:
            return None
        return AnalyzeResponse.model_validate(cached_payload)
    except Exception as exc:
        logger.warning("Не удалось прочитать запись из %s: %s", CACHE_PATH, exc)
        return None


def _write_to_cache(cache_key: str, response_obj: AnalyzeResponse) -> None:
    """Сохраняет результат анализа в локальный cache.json."""
    cache_store: dict = {}
    if CACHE_PATH.exists():
        try:
            with open(CACHE_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    cache_store = loaded
        except Exception as exc:
            logger.warning("Повреждённый %s будет перезаписан: %s", CACHE_PATH, exc)

    cache_store[cache_key] = response_obj.model_dump(mode="json")
    try:
        tmp_path = CACHE_PATH.with_suffix(CACHE_PATH.suffix + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cache_store, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, CACHE_PATH)  # атомарно: параллельный запрос не увидит полуфайл
    except Exception as exc:
        logger.error("Ошибка записи в кэш-файл %s: %s", CACHE_PATH, exc)


@app.get("/health", tags=["System"])
async def health_check() -> dict[str, str]:
    """Проверка доступности сервиса."""
    return {
        "status": "ok",
        "service": "SkillSync AI Backend",
        "environment": settings.environment,
    }


@app.get("/api/market/status", tags=["System"])
async def market_data_status() -> dict:
    """Какие роли/регионы готовы к анализу и сколько данных загружено (для дата-инженера и фронтенда)."""
    status = await market_status()
    ai = get_ai_settings()
    status["llm"] = {"provider": ai.provider, "model": ai.openai_model, "api_key_set": bool(ai.openai_api_key)}
    return status


@app.get("/api/professions", tags=["System"])
async def professions_catalog() -> dict:
    """Каталог «сфера -> профессия» для выбора на фронтенде (slug передаётся в /api/analyze как target_role)."""
    return await list_professions()


@app.post("/api/analyze", response_model=AnalyzeResponse, tags=["Analysis"])
async def analyze_syllabus(
    file: UploadFile = File(..., description="PDF-файл учебного силлабуса (до 10 МБ)"),
    target_role: str = Form(
        default="backend",
        description="Профессия: slug из /api/professions или название на ru/kk/en (опечатки допустимы)",
    ),
    region_mode: Literal["local", "remote"] = Form(
        default="local",
        description="Режим региона: local (рынок Казахстана) или remote (удалённая работа)",
    ),
) -> AnalyzeResponse:
    """Анализирует PDF-силлабус студента и возвращает полный отчёт по 6 фичам SkillSync AI."""
    total_start = time.perf_counter()

    # Этап 1: Чтение байтов загруженного файла
    t0 = time.perf_counter()
    file_bytes = await file.read()
    read_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "Этап 1 [Чтение UploadFile]: файл='%s', размер=%d байт, время=%.2f мс",
        file.filename,
        len(file_bytes),
        read_ms,
    )

    # Этап 2: Свежесть данных рынка. Снимок hh устарел -> парсим hh и обновляем БД; hh недоступен ->
    # работаем на том, что уже есть в БД (старый снимок / ручная загрузка дата-инженера).
    t0 = time.perf_counter()
    role_key = await resolve_role(target_role)  # неизвестная роль -> 422
    freshness = await ensure_fresh(role_key, region_mode)
    logger.info(
        "Этап 2 [Свежесть рынка]: role='%s', region='%s', статус=%s %s, время=%.2f мс",
        role_key, region_mode, freshness.status, freshness.detail, (time.perf_counter() - t0) * 1000,
    )

    # Этап 3: Рыночная аналитика из SQL-БД (нужна и для ключа кэша, и для анализа).
    # Нет данных в БД -> MarketDataUnavailableError (503).
    t0 = time.perf_counter()
    try:
        market_pulse = await fetch_market_pulse(target_role=role_key, region_mode=region_mode)
    except MarketDataUnavailableError as exc:
        if freshness.status in ("failed", "backoff"):
            raise MarketDataUnavailableError(
                f"{exc.message.rstrip('.')}. Живой парсинг hh не удался: {freshness.detail}"
            ) from exc
        raise
    db_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "Этап 3 [MarketPulse БД]: источник='%s', вакансий=%d, время=%.2f мс",
        market_pulse.data_source,
        market_pulse.total_vacancies,
        db_ms,
    )

    # Этап 4: Проверка SHA-256 кэша
    t0 = time.perf_counter()
    cache_key = _compute_cache_key(
        file_bytes=file_bytes,
        market_pulse=market_pulse,
        region_mode=region_mode,
    )
    cached_response = _read_from_cache(cache_key)
    cache_lookup_ms = (time.perf_counter() - t0) * 1000

    if cached_response is not None:
        total_ms = (time.perf_counter() - total_start) * 1000
        logger.info(
            "CACHE HIT [sha256=%s...]: проверка кэша=%.2f мс | общее время=%.2f мс",
            cache_key[:12],
            cache_lookup_ms,
            total_ms,
        )
        return cached_response

    logger.info(
        "CACHE MISS [sha256=%s...]: проверка кэша=%.2f мс",
        cache_key[:12],
        cache_lookup_ms,
    )

    # Этап 5: Валидация и извлечение текста PDF в памяти (PyMuPDF)
    t0 = time.perf_counter()
    syllabus_text = validate_and_extract_pdf_text(
        file_bytes=file_bytes,
        content_type=file.content_type,
    )
    pdf_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "Этап 5 [Парсинг PDF]: извлечено=%d символов, время=%.2f мс",
        len(syllabus_text),
        pdf_ms,
    )

    # Этап 6: Генерация ИИ-анализа по всем 6 фичам
    t0 = time.perf_counter()
    analysis_result = await generate_ai_analysis(
        syllabus_text=syllabus_text,
        market_pulse=market_pulse,
        target_role=target_role,
        region_mode=region_mode,
    )
    ai_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "Этап 6 [AI Engine]: role='%s', region='%s', время=%.2f мс",
        analysis_result.target_role,
        analysis_result.region_mode,
        ai_ms,
    )

    # Этап 7: Сохранение результата в cache.json (неполный ответ не кэшируем — следующий запрос повторит попытку)
    t0 = time.perf_counter()
    if analysis_result.bridge_project is not None and analysis_result.resume_bullets:
        _write_to_cache(cache_key=cache_key, response_obj=analysis_result)
    else:
        logger.warning("Ответ неполный (нет пет-проекта или резюме) — в кэш не записан")
    cache_write_ms = (time.perf_counter() - t0) * 1000

    total_ms = (time.perf_counter() - total_start) * 1000
    logger.info(
        "Этап 7 [Запись кэша]: %.2f мс | ИТОГО /api/analyze завершён за %.2f мс",
        cache_write_ms,
        total_ms,
    )

    return analysis_result
