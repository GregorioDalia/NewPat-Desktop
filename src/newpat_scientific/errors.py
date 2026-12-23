class NewPatError(Exception):
    """Base exception for errors that should be shown directly to the user."""


class ValidationError(NewPatError):
    """Raised when an input is missing or incompatible with a workflow."""


class LocalizedValidationError(ValidationError):
    """Keep both renderings of a diagnostic so switching language needs no new validation."""

    def __init__(self, code: str, language: str, *, it: str, en: str):
        self.code = code
        self.translations = {"it": it, "en": en}
        super().__init__(en if language == "en" else it)


class PlanExecutionError(ValidationError):
    """An execution/preflight failure with a stable language-independent code."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")
