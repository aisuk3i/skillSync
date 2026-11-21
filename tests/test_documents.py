"""Тесты разбора документов (app/services/documents.py): PDF, DOCX, XLSX.

Файлы генерируются в памяти прямо в тесте (PyMuPDF, python-docx, openpyxl) — внешних файлов не нужно.
Запуск: ./venv/bin/python -m unittest tests.test_documents -v
"""
from __future__ import annotations

import io
import unittest
import zipfile

import docx
import fitz  # PyMuPDF
import openpyxl

from app.config import settings
from app.exceptions import FileTooLargeError, InvalidFileTypeError, UnreadablePDFError
from app.services.documents import clean_text, detect_format, extract_document, extract_text

SYLLABUS_RU = (
    "Силлабус дисциплины «Основы программирования»\n"
    "Неделя 1: программирование на Python, функции и модули.\n"
    "Неделя 2: реляционные базы данных и язык SQL.\n"
    "Курсовой проект: разработка консольного приложения.\n"
)
SYLLABUS_KK = "Пән силлабусы: Python тілінде бағдарламалау, деректер қоры және SQL тілі. Қазақша мәтін тексеріледі. " * 2
RUP_ROWS = [
    ["Семестр", "Дисциплина", "Кредиты"],
    ["5", "Базы данных", "5"],
    ["5", "КВ 1: Веб-разработка на Django / Разработка на Java EE", "5"],
    ["6", "Машинное обучение", "6"],
]


def text_of(data: bytes) -> str:
    return extract_text(data)[1]


def make_pdf(*pages: str, **save_kw) -> bytes:
    """PDF из текстов страниц. insert_htmlbox умеет кириллицу/казахский встроенными шрифтами."""
    doc = fitz.open()
    for body in pages:
        page = doc.new_page()
        if body:
            html = "".join(f"<p>{line}</p>" for line in body.split("\n") if line)
            page.insert_htmlbox(fitz.Rect(40, 40, 560, 800), html)
    data = doc.tobytes(**save_kw)
    doc.close()
    return data


def make_table_pdf(rows: list[list[str]]) -> bytes:
    """PDF с таблицей из линий — как РУП, экспортированный из Excel/Word."""
    doc = fitz.open()
    page = doc.new_page()
    page.insert_htmlbox(fitz.Rect(40, 30, 560, 60), "<p>Рабочий учебный план 6B06102 Информационные системы</p>")
    widths, x0, y0, h = [60, 330, 80], 40, 80, 24
    for i, row in enumerate(rows):
        x = x0
        for w, cell in zip(widths, row):
            r = fitz.Rect(x, y0 + i * h, x + w, y0 + (i + 1) * h)
            page.draw_rect(r, color=(0, 0, 0), width=0.7)
            page.insert_htmlbox(r + (3, 3, -3, -3), f"<span style='font-size:9px'>{cell}</span>")
            x += w
    data = doc.tobytes()
    doc.close()
    return data


def make_image_only_pdf() -> bytes:
    """Имитация скана: страница с картинкой и без текстового слоя."""
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 50, 50), False)
    pix.clear_with(200)
    doc = fitz.open()
    page = doc.new_page()
    page.insert_image(fitz.Rect(50, 50, 400, 400), pixmap=pix)
    data = doc.tobytes()
    doc.close()
    return data


def make_docx(paragraphs: list[str], table: list[list[str]] | None = None) -> bytes:
    d = docx.Document()
    for p in paragraphs[:1]:
        d.add_paragraph(p)
    if table:
        t = d.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, v in enumerate(row):
                t.rows[r].cells[c].text = v
    for p in paragraphs[1:]:
        d.add_paragraph(p)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def make_xlsx(sheets: dict[str, list[list]], hidden: tuple[str, ...] = ()) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
        if name in hidden:
            ws.sheet_state = "hidden"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class CleanTextTests(unittest.TestCase):
    def test_spaces_tabs_nbsp_collapse(self):
        self.assertEqual(clean_text("a  b\t\tc    d"), "a b c d")

    def test_line_edges_trimmed(self):
        self.assertEqual(clean_text("  first line   \n   second  "), "first line\nsecond")

    def test_many_newlines_become_paragraph(self):
        self.assertEqual(clean_text("a\n\n\n\n\nb\n\nc\nd"), "a\n\nb\n\nc\nd")

    def test_empty_and_whitespace_only(self):
        self.assertEqual(clean_text(""), "")
        self.assertEqual(clean_text(" \n\t\n   "), "")


class FormatDetectionTests(unittest.TestCase):
    """Формат — по содержимому: MIME и расширение не важны."""

    def test_signatures(self):
        self.assertEqual(detect_format(make_pdf(SYLLABUS_RU)), "pdf")
        self.assertEqual(detect_format(make_docx([SYLLABUS_RU])), "docx")
        self.assertEqual(detect_format(make_xlsx({"Лист": [["a"]]})), "xlsx")

    def test_old_office_formats_rejected_with_hint(self):
        with self.assertRaises(InvalidFileTypeError) as ctx:
            detect_format(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 100)
        self.assertIn(".docx/.xlsx", ctx.exception.message)

    def test_garbage_and_text_rejected(self):
        for data in (b"this is definitely not a pdf" * 10, SYLLABUS_RU.encode("utf-8"), b"0" * 500):
            with self.subTest(data=data[:10]), self.assertRaises(InvalidFileTypeError) as ctx:
                text_of(data)
            self.assertEqual(ctx.exception.error_code, "INVALID_FILE_TYPE")

    def test_other_zip_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("readme.txt", "hello")
        with self.assertRaises(InvalidFileTypeError):
            detect_format(buf.getvalue())

    def test_zip_bomb_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", b"0" * (settings.max_unzipped_bytes + 1))
        data = buf.getvalue()
        self.assertLess(len(data), settings.max_pdf_size_bytes)
        with self.assertRaises(FileTooLargeError):
            detect_format(data)


class LimitsTests(unittest.TestCase):
    def test_empty_file(self):
        with self.assertRaises(UnreadablePDFError) as ctx:
            text_of(b"")
        self.assertIn("пуст", ctx.exception.message)

    def test_too_large_file(self):
        with self.assertRaises(FileTooLargeError) as ctx:
            text_of(b"%PDF-1.7\n" + b"0" * settings.max_pdf_size_bytes)
        self.assertIn("10", ctx.exception.message)

    def test_truncated_to_max_chars(self):
        line = "Тема: проектирование REST API, тестирование, контейнеризация и CI/CD пайплайны."
        rows = [[line, i] for i in range(settings.max_extracted_chars // 40)]
        self.assertEqual(len(text_of(make_xlsx({"Лист": rows}))), settings.max_extracted_chars)

    def test_filename_in_error_message(self):
        with self.assertRaises(InvalidFileTypeError) as ctx:
            extract_document(b"garbage" * 50, "rup.xls")
        self.assertTrue(ctx.exception.message.startswith("«rup.xls»:"))


class PdfTests(unittest.TestCase):
    def test_russian_syllabus_extracted(self):
        doc = extract_document(make_pdf(SYLLABUS_RU), "s.pdf")
        self.assertEqual((doc.name, doc.format), ("s.pdf", "pdf"))
        self.assertIn("программирование на Python", doc.text)
        self.assertIn("«Основы программирования»", doc.text)
        self.assertNotIn("\n\n\n", doc.text)

    def test_kazakh_letters_preserved(self):
        text = text_of(make_pdf(SYLLABUS_KK))
        for word in ("бағдарламалау", "қоры", "Қазақша", "тексеріледі"):
            self.assertIn(word, text)

    def test_multi_page_order_and_empty_pages(self):
        p1 = "Страница один: введение в алгоритмы и структуры данных, сложность алгоритмов."
        p3 = "Страница три: объектно-ориентированное программирование, классы и наследование."
        text = text_of(make_pdf(p1, "", p3))
        self.assertLess(text.index("Страница один"), text.index("Страница три"))

    def test_table_rows_kept_together(self):
        text = text_of(make_table_pdf(RUP_ROWS))
        self.assertIn("Рабочий учебный план", text)
        self.assertIn("5 | Базы данных | 5", text)
        self.assertIn("6 | Машинное обучение | 6", text)
        self.assertLess(text.index("Рабочий учебный план"), text.index("Семестр | Дисциплина"))

    def test_owner_password_only_pdf_is_readable(self):
        data = make_pdf(SYLLABUS_RU, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", permissions=0)
        self.assertIn("язык SQL", text_of(data))

    def test_user_password_pdf(self):
        data = make_pdf(SYLLABUS_RU, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="user", owner_pw="owner")
        with self.assertRaises(UnreadablePDFError) as ctx:
            text_of(data)
        self.assertIn("паролем", ctx.exception.message)

    def test_truncated_pdf(self):
        data = make_pdf(SYLLABUS_RU)
        fitz.TOOLS.mupdf_display_errors(False)
        try:
            with self.assertRaises(UnreadablePDFError):
                text_of(data[: len(data) // 3])
        finally:
            fitz.TOOLS.mupdf_display_errors(True)

    def test_scan_without_text_layer(self):
        with self.assertRaises(UnreadablePDFError) as ctx:
            text_of(make_image_only_pdf())
        self.assertIn("скан", ctx.exception.message)

    def test_min_chars_boundary(self):
        short = "Я" * (settings.min_extracted_chars - 1)
        exact = "Я" * settings.min_extracted_chars
        with self.assertRaises(UnreadablePDFError):
            text_of(make_pdf(short))
        self.assertEqual(text_of(make_pdf(exact)), exact)


class DocxTests(unittest.TestCase):
    def test_paragraphs_and_table_in_order(self):
        data = make_docx(["Рабочий учебный план, специальность Информационные системы, 4 года обучения",
                          "Элективные дисциплины выбираются студентом до начала семестра."], RUP_ROWS)
        doc = extract_document(data, "rup.docx")
        self.assertEqual(doc.format, "docx")
        self.assertIn("5 | КВ 1: Веб-разработка на Django / Разработка на Java EE | 5", doc.text)
        self.assertLess(doc.text.index("специальность"), doc.text.index("Семестр | Дисциплина"))
        self.assertLess(doc.text.index("Машинное обучение"), doc.text.index("Элективные дисциплины"))

    def test_merged_cells_not_duplicated(self):
        d = docx.Document()
        d.add_paragraph("Учебный план бакалавриата по направлению Информационные системы и технологии, очная форма.")
        t = d.add_table(rows=1, cols=3)
        t.rows[0].cells[0].merge(t.rows[0].cells[1]).text = "Модуль программирования"
        t.rows[0].cells[2].text = "10"
        buf = io.BytesIO()
        d.save(buf)
        self.assertIn("Модуль программирования | 10", text_of(buf.getvalue()))

    def test_empty_docx(self):
        with self.assertRaises(UnreadablePDFError) as ctx:
            text_of(make_docx([""]))
        self.assertIn("пустой", ctx.exception.message)


class XlsxTests(unittest.TestCase):
    def test_sheets_rows_and_number_format(self):
        data = make_xlsx({
            "1 курс": [["Семестр", "Код", "Дисциплина", "Кредиты"], [1, "INF101", "Основы программирования на Python", 5.0],
                       [None, None, None, None], [2, "КВ", "Компонент по выбору: Linux / Windows Server", 5]],
            "2 курс": [[3, "DB201", "Базы данных и SQL", 6]],
        })
        doc = extract_document(data, "rup.xlsx")
        self.assertEqual(doc.format, "xlsx")
        self.assertIn("=== Лист: 1 курс ===", doc.text)
        self.assertIn("1 | INF101 | Основы программирования на Python | 5", doc.text)  # 5.0 -> 5
        self.assertIn("3 | DB201 | Базы данных и SQL | 6", doc.text)
        self.assertNotIn("None", doc.text)

    def test_hidden_sheets_skipped(self):
        data = make_xlsx({"План": [["Дисциплина: Алгоритмы и структуры данных, проектирование баз данных и SQL", "5"]] * 2,
                          "Служебный": [["секретная формула расчёта нагрузки"]]}, hidden=("Служебный",))
        self.assertNotIn("секретная", text_of(data))


if __name__ == "__main__":
    unittest.main()
