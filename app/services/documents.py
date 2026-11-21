"""Разбор загруженных документов (силлабусы, рабочий учебный план): PDF, DOCX, XLSX — в памяти, без диска.

Формат определяется по содержимому (сигнатуре), а не по MIME/расширению: браузеры и ОС шлют
`application/octet-stream`, `application/pdf; charset=...` и т.п. Таблицы превращаются в строки
«ячейка | ячейка | ...», чтобы дисциплины, семестры и кредиты РУП не перемешались.

Ошибки — SkillSyncPDFError-наследники (HTTP 400): InvalidFileTypeError, FileTooLargeError, UnreadablePDFError.
"""
from __future__ import annotations

import datetime as dt
import io
import re
import warnings
import zipfile
from dataclasses import dataclass
from typing import Any, Iterable, Optional

import fitz  # PyMuPDF

from app.config import settings
from app.exceptions import FileTooLargeError, InvalidFileTypeError, UnreadablePDFError

FORMATS = ("pdf", "docx", "xlsx")
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # старые .doc / .xls


@dataclass(frozen=True)
class ParsedDocument:
    name: str
    format: str  # pdf | docx | xlsx
    text: str


def clean_text(raw_text: str) -> str:
    """Очищает текст от мусорных пробелов, табуляций и лишних переносов строк."""
    text = raw_text.replace("\xa0", " ").replace("\t", " ")
    text = re.sub(r"[ ]{2,}", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _row_line(cells: Iterable[Any]) -> str:
    """Строка таблицы -> «a | b | c»: пустые ячейки и повторы объединённых ячеек выкидываются."""
    out: list[str] = []
    for c in cells:
        v = re.sub(r"\s+", " ", str(c if c is not None else "")).strip()
        if v and (not out or out[-1] != v):
            out.append(v)
    return " | ".join(out)


# --------------------------------------------------------------------------- #
# Определение формата
# --------------------------------------------------------------------------- #
def detect_format(data: bytes) -> str:
    # ZIP (DOCX/XLSX) проверяем первым: в сжатых байтах архива случайно может встретиться «%PDF»
    if b"%PDF" in data[:1024] and not data.startswith(b"PK\x03\x04"):
        return "pdf"
    if data.startswith(_OLE_MAGIC):
        raise InvalidFileTypeError(
            "Старый формат .doc/.xls не поддерживается. Пересохраните файл как .docx/.xlsx или PDF."
        )
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                infos = zf.infolist()
        except zipfile.BadZipFile as exc:
            raise UnreadablePDFError(f"Повреждённый DOCX/XLSX-архив: {exc}") from exc
        if sum(i.file_size for i in infos) > settings.max_unzipped_bytes:
            raise FileTooLargeError("Распакованный DOCX/XLSX слишком большой (больше 100 МБ).")
        names = {i.filename for i in infos}
        if "word/document.xml" in names:
            return "docx"
        if "xl/workbook.xml" in names:
            return "xlsx"
    raise InvalidFileTypeError("Неподдерживаемый формат файла. Загрузите PDF, Word (.docx) или Excel (.xlsx).")


# --------------------------------------------------------------------------- #
# Извлечение текста
# --------------------------------------------------------------------------- #
def _pdf_page_text(page: "fitz.Page") -> str:
    """Текст страницы; таблицы (если PyMuPDF их нашёл) — построчно, остальной текст — в порядке на странице."""
    try:
        tables = list(page.find_tables().tables)
    except Exception:  # noqa: BLE001 — эвристика поиска таблиц не должна ронять разбор
        tables = []
    if not tables:
        return page.get_text("text")
    rects = [fitz.Rect(t.bbox) for t in tables]
    items: list[tuple[float, str]] = []
    for b in page.get_text("blocks"):
        x0, y0, x1, y1, txt, _, btype = b[:7]
        if btype != 0:  # картинка
            continue
        r = fitz.Rect(x0, y0, x1, y1)
        if any(abs(r & tr) >= 0.5 * abs(r) for tr in rects):  # блок внутри таблицы — возьмём из таблицы
            continue
        items.append((y0, txt))
    for t, tr in zip(tables, rects):
        rows = [_row_line(row) for row in t.extract()]
        items.append((tr.y0, "\n".join(x for x in rows if x)))
    items.sort(key=lambda x: x[0])
    return "\n".join(txt for _, txt in items)


def _pdf_text(data: bytes) -> str:
    try:
        with fitz.open(stream=data, filetype="pdf") as doc:
            if doc.is_encrypted:
                raise UnreadablePDFError("PDF-документ защищён паролем. Снимите защиту и загрузите файл повторно.")
            parts: list[str] = []
            total = 0
            for page in doc:
                txt = _pdf_page_text(page)
                parts.append(txt)
                total += len(txt)
                if total > settings.max_extracted_chars * 2:  # дальше всё равно обрежем
                    break
    except UnreadablePDFError:
        raise
    except Exception as exc:
        raise UnreadablePDFError(f"Ошибка при чтении структуры PDF-файла: {exc}") from exc
    return "\n".join(parts)


def _docx_text(data: bytes) -> str:
    try:
        from docx import Document
        from docx.table import Table

        doc = Document(io.BytesIO(data))
        lines: list[str] = []
        for item in doc.iter_inner_content():
            if isinstance(item, Table):
                lines.extend(_row_line(c.text for c in row.cells) for row in item.rows)
            else:
                lines.append(item.text)
    except Exception as exc:
        raise UnreadablePDFError(f"Ошибка при чтении Word-документа: {exc}") from exc
    return "\n".join(lines)


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (dt.datetime, dt.date)):
        return v.date().isoformat() if isinstance(v, dt.datetime) else v.isoformat()
    return str(v)


def _xlsx_text(data: bytes) -> str:
    try:
        import openpyxl

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # openpyxl ругается на расширения валидации/стили — для текста неважно
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        lines: list[str] = []
        total = 0
        try:
            for ws in wb.worksheets:
                if getattr(ws, "sheet_state", "visible") != "visible":
                    continue
                lines.append(f"=== Лист: {ws.title} ===")
                for row in ws.iter_rows(values_only=True):
                    line = _row_line(_cell(v) for v in row)
                    if line:
                        lines.append(line)
                        total += len(line)
                    if total > settings.max_extracted_chars * 2:
                        break
        finally:
            wb.close()
    except Exception as exc:
        raise UnreadablePDFError(f"Ошибка при чтении Excel-файла: {exc}") from exc
    return "\n".join(lines)


_EXTRACTORS = {"pdf": _pdf_text, "docx": _docx_text, "xlsx": _xlsx_text}


def extract_text(file_bytes: bytes) -> tuple[str, str]:
    """Валидирует файл и извлекает очищенный текст. Возвращает (формат, текст)."""
    if not file_bytes:
        raise UnreadablePDFError("Загруженный файл пуст (0 байт).")
    if len(file_bytes) > settings.max_pdf_size_bytes:
        size_mb = round(len(file_bytes) / (1024 * 1024), 2)
        raise FileTooLargeError(f"Размер файла составляет {size_mb} МБ, что превышает лимит в 10 МБ.")

    fmt = detect_format(file_bytes)
    text = clean_text(_EXTRACTORS[fmt](file_bytes))
    if len(text) < settings.min_extracted_chars:
        hint = "Возможно, документ — скан-картинка без текстового слоя." if fmt == "pdf" else "Похоже, документ пустой."
        raise UnreadablePDFError(
            f"Извлечено слишком мало текста ({len(text)} симв., минимум — {settings.min_extracted_chars}). {hint}"
        )
    return fmt, text[: settings.max_extracted_chars]


def extract_document(file_bytes: bytes, filename: Optional[str]) -> ParsedDocument:
    """Как extract_text, но с именем файла (в ошибках тоже — при нескольких файлах понятно, какой битый)."""
    name = (filename or "document").strip() or "document"
    try:
        fmt, text = extract_text(file_bytes)
    except (InvalidFileTypeError, FileTooLargeError, UnreadablePDFError) as exc:
        exc.message = f"«{name}»: {exc.message}"
        exc.args = (exc.message,)
        raise
    return ParsedDocument(name=name, format=fmt, text=text)
