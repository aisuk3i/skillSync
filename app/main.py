"""FastAPI entrypoint for SkillSync AI (Backend Part 2)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Literal, Optional, Sequence

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.database.db_repository import engine, fetch_market_pulse, list_professions, market_status, resolve_role
from app.database.schema import init_db
from app.exceptions import MarketDataUnavailableError, SkillSyncPDFError
from app.schemas import AnalyzeResponse, MarketPulse
from app.services.ai.config import get_settings as get_ai_settings
from app.services.ai.prompts import PROMPT_VERSION
from app.services.ai_engine import AIConfigError, AIEngineError, generate_ai_analysis
from app.services.documents import ParsedDocument, extract_document
from app.services.market import ensure_fresh_nonblocking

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
        "Инфраструктурное API хакатон-проекта SkillSync AI: разбор силлабусов и рабочих учебных планов "
        "(PDF / DOCX / XLSX), аналитика рынка труда (живой парсинг hh.kz с кэшем в SQL-БД), "
        "SHA-256 кэширование, ИИ-анализ 6 фич и советы по элективам."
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
# Статический фронтенд (папка frontend/): открывается по http://<сервер>/ — тот же origin, что и API
FRONTEND_DIR = Path(os.getenv("FRONTEND_DIR", Path(__file__).resolve().parents[1] / "frontend"))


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


def _compute_cache_key(files: Sequence[tuple[str, bytes]], market_pulse: MarketPulse, region_mode: str,
                       document_type: str = "syllabus", language: Optional[str] = None) -> str:
    """Детерминированный SHA-256 ключ кэша.

    Входит всё, что влияет на результат: тип и файлы (имя + содержимое, по порядку), РЕАЛЬНАЯ роль и регион,
    срез рынка из БД (обновили вакансии — ключ меняется), провайдер/модель LLM и версия промптов."""
    ai = get_ai_settings()
    hasher = hashlib.sha256()
    hasher.update(f"{document_type}:{language or 'auto'}".encode("utf-8"))
    for name, data in files:
        hasher.update(b"::file::")
        hasher.update(name.encode("utf-8"))
        hasher.update(hashlib.sha256(data).digest())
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


@app.delete("/api/cache", tags=["System"])
async def clear_cache() -> dict:
    """Очищает кэш ответов анализа (cache.json). Данные рынка в БД не трогает."""
    removed = 0
    if CACHE_PATH.exists():
        try:
            with open(CACHE_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            removed = len(loaded) if isinstance(loaded, dict) else 0
        except Exception:  # noqa: BLE001 — битый файл тоже удаляем
            pass
        CACHE_PATH.unlink()
    logger.info("Кэш анализа очищен: удалено записей %d", removed)
    return {"message": f"Кэш анализа очищен (записей: {removed})", "removed": removed}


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


def _check_upload_count(uploads: Sequence[UploadFile], document_type: str) -> None:
    if not uploads:
        raise ValueError("Загрузите хотя бы один файл (поле files).")
    if document_type == "curriculum" and len(uploads) != 1:
        raise ValueError(f"Рабочий учебный план загружается одним файлом, получено файлов: {len(uploads)}.")
    if document_type == "syllabus" and len(uploads) > settings.max_syllabus_files:
        raise ValueError(f"Можно загрузить не больше {settings.max_syllabus_files} силлабусов за раз, получено: {len(uploads)}.")


@app.post("/api/analyze", response_model=AnalyzeResponse, tags=["Analysis"])
async def analyze_documents(
    files: Optional[List[UploadFile]] = File(
        default=None,
        description="Силлабусы (1..10 файлов) или один рабочий учебный план: PDF, DOCX или XLSX, до 10 МБ каждый",
    ),
    file: Optional[UploadFile] = File(default=None, description="Устаревшее поле: один файл (то же, что files)"),
    document_type: Literal["syllabus", "curriculum"] = Form(
        default="syllabus",
        description="syllabus — силлабусы курсов; curriculum — рабочий учебный план (РУП) на весь срок обучения",
    ),
    target_role: str = Form(
        default="backend",
        description="Профессия: slug из /api/professions или название на ru/kk/en (опечатки допустимы)",
    ),
    region_mode: Literal["local", "remote"] = Form(
        default="local",
        description="Режим региона: local (рынок Казахстана) или remote (удалённая работа)",
    ),
    language: Optional[Literal["ru", "kk", "en"]] = Form(
        default=None,
        description="Язык ответа (ru | kk | en). Не задан — по языку документов (многоязычный РУП -> ru)",
    ),
    force_refresh: bool = Form(default=False, description="true — не брать ответ из кэша, проанализировать заново"),
) -> AnalyzeResponse:
    """Анализирует силлабус(ы) или рабочий учебный план и возвращает отчёт по 6 фичам (+ элективы для РУП)."""
    total_start = time.perf_counter()
    uploads = [*(files or []), *([file] if file is not None else [])]
    _check_upload_count(uploads, document_type)  # ValueError -> 422

    # Этап 1: чтение и разбор файлов ДО обращения к рынку: битый файл -> 400, hh не трогаем.
    # PyMuPDF/openpyxl синхронные — в отдельном потоке, чтобы не блокировать event loop.
    t0 = time.perf_counter()
    raw: list[tuple[str, bytes]] = [
        ((u.filename or "").strip() or f"document_{i}", await u.read()) for i, u in enumerate(uploads, 1)
    ]
    docs: list[ParsedDocument] = await asyncio.to_thread(lambda: [extract_document(data, name) for name, data in raw])
    logger.info(
        "Этап 1 [Документы]: тип=%s, файлов=%d (%s), символов=%d, время=%.2f мс",
        document_type, len(docs), ", ".join(f"{d.name}:{d.format}" for d in docs),
        sum(len(d.text) for d in docs), (time.perf_counter() - t0) * 1000,
    )

    # Этап 2: свежесть данных рынка. Данных пары нет -> ждём парсинг hh; есть, но устарели -> обновляем
    # в фоне и отвечаем по текущим; hh недоступен -> работаем на том, что уже есть в БД.
    t0 = time.perf_counter()
    role_key = await resolve_role(target_role)  # неизвестная роль -> 422
    freshness = await ensure_fresh_nonblocking(role_key, region_mode)
    logger.info(
        "Этап 2 [Свежесть рынка]: role='%s', region='%s', статус=%s %s, время=%.2f мс",
        role_key, region_mode, freshness.status, freshness.detail, (time.perf_counter() - t0) * 1000,
    )

    # Этап 3: рыночная аналитика из SQL-БД (нужна и для ключа кэша, и для анализа).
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
    logger.info(
        "Этап 3 [MarketPulse БД]: вакансий=%d, время=%.2f мс",
        market_pulse.total_vacancies, (time.perf_counter() - t0) * 1000,
    )

    # Этап 4: проверка SHA-256 кэша
    t0 = time.perf_counter()
    cache_key = _compute_cache_key(raw, market_pulse, region_mode, document_type, language)
    cached_response = None if force_refresh else _read_from_cache(cache_key)
    cache_lookup_ms = (time.perf_counter() - t0) * 1000
    if cached_response is not None:
        logger.info(
            "CACHE HIT [sha256=%s...]: проверка кэша=%.2f мс | общее время=%.2f мс",
            cache_key[:12], cache_lookup_ms, (time.perf_counter() - total_start) * 1000,
        )
        return cached_response
    logger.info("CACHE MISS [sha256=%s...]: проверка кэша=%.2f мс", cache_key[:12], cache_lookup_ms)

    # Этап 5: ИИ-анализ (6 фич + элективы для РУП)
    t0 = time.perf_counter()
    analysis_result = await generate_ai_analysis(
        [(d.name, d.text) for d in docs],
        market_pulse=market_pulse,
        target_role=target_role,
        region_mode=region_mode,
        document_type=document_type,
        language=language,
    )
    logger.info(
        "Этап 5 [AI Engine]: role='%s', region='%s', элективов=%d, время=%.2f мс",
        analysis_result.target_role, analysis_result.region_mode,
        len(analysis_result.elective_recommendations), (time.perf_counter() - t0) * 1000,
    )

    # Этап 6: сохранение в cache.json (неполный ответ не кэшируем — следующий запрос повторит попытку)
    if analysis_result.bridge_project is not None and analysis_result.resume_bullets:
        _write_to_cache(cache_key=cache_key, response_obj=analysis_result)
    else:
        logger.warning("Ответ неполный (нет пет-проекта или резюме) — в кэш не записан")
    logger.info("ИТОГО /api/analyze завершён за %.2f мс", (time.perf_counter() - total_start) * 1000)
    return analysis_result


# Фронтенд монтируется последним: API-роуты (/api/*, /health, /docs) имеют приоритет над статикой.
class RevalidatingStaticFiles(StaticFiles):
    """Статика с `Cache-Control: no-cache`: браузер сверяется с сервером по ETag (304, если файл не менялся),
    поэтому после обновления фронтенда пользователи не сидят на старом JS из кэша."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


if FRONTEND_DIR.is_dir():
    app.mount("/", RevalidatingStaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
else:
    logger.warning("Папка фронтенда не найдена: %s — GET / вернёт 404", FRONTEND_DIR)
