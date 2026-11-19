"""Custom domain exceptions for SkillSync AI."""


class MarketDataUnavailableError(Exception):
    """В БД нет данных рынка труда (БД недоступна или пуста) -> HTTP 503."""

    error_code = "MARKET_DATA_UNAVAILABLE"

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class SkillSyncPDFError(Exception):
    """Base exception for PDF validation and parsing errors."""

    def __init__(self, message: str, error_code: str = "PDF_PROCESSING_ERROR") -> None:
        self.message = message
        self.error_code = error_code
        super().__init__(self.message)


class InvalidFileTypeError(SkillSyncPDFError):
    """Raised when uploaded file is not a valid PDF MIME type."""

    def __init__(
        self,
        message: str = "Недопустимый формат файла. Ожидается PDF-документ (application/pdf).",
    ) -> None:
        super().__init__(message=message, error_code="INVALID_FILE_TYPE")


class FileTooLargeError(SkillSyncPDFError):
    """Raised when uploaded PDF exceeds the maximum allowed size."""

    def __init__(
        self,
        message: str = "Размер PDF-файла превышает максимально допустимый лимит в 10 МБ.",
    ) -> None:
        super().__init__(message=message, error_code="FILE_TOO_LARGE")


class UnreadablePDFError(SkillSyncPDFError):
    """Raised when PDF cannot be parsed or contains fewer than 100 readable characters."""

    def __init__(
        self,
        message: str = (
            "Не удалось извлечь достаточный объём текста из PDF. "
            "Убедитесь, что файл не повреждён, не защищён паролем и не является отсканированным изображением без текстового слоя."
        ),
    ) -> None:
        super().__init__(message=message, error_code="UNREADABLE_PDF")
