"""Custom domain exceptions for SkillSync AI."""


class MarketDataUnavailableError(Exception):
    """В БД нет данных рынка труда (БД недоступна или пуста) -> HTTP 503."""

    error_code = "MARKET_DATA_UNAVAILABLE"

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class SkillSyncPDFError(Exception):
    """Ошибки загрузки и разбора документов (PDF / DOCX / XLSX) -> HTTP 400."""

    def __init__(self, message: str, error_code: str = "PDF_PROCESSING_ERROR") -> None:
        self.message = message
        self.error_code = error_code
        super().__init__(self.message)


class InvalidFileTypeError(SkillSyncPDFError):
    """Файл не PDF / DOCX / XLSX (формат определяется по содержимому)."""

    def __init__(
        self,
        message: str = "Недопустимый формат файла. Загрузите PDF, Word (.docx) или Excel (.xlsx).",
    ) -> None:
        super().__init__(message=message, error_code="INVALID_FILE_TYPE")


class FileTooLargeError(SkillSyncPDFError):
    """Файл больше допустимого лимита."""

    def __init__(
        self,
        message: str = "Размер файла превышает максимально допустимый лимит в 10 МБ.",
    ) -> None:
        super().__init__(message=message, error_code="FILE_TOO_LARGE")


class UnreadablePDFError(SkillSyncPDFError):
    """Документ не читается или в нём меньше 100 символов текста."""

    def __init__(
        self,
        message: str = (
            "Не удалось извлечь достаточный объём текста из документа. "
            "Убедитесь, что файл не повреждён, не защищён паролем и не является сканом без текстового слоя."
        ),
    ) -> None:
        super().__init__(message=message, error_code="UNREADABLE_PDF")
