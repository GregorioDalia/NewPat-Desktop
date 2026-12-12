"""Client errors and compatibility imports for shared scientific validation."""

from newpat_scientific.errors import NewPatError, ValidationError

__all__ = ["NewPatError", "ValidationError", "RuntimeExecutionError", "RuntimeInterruptedError", "Cancelled"]


class DesktopMessageError(ValidationError):
    """Desktop error with a stable translation key and a diagnostic fallback."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class InputValidationError(ValidationError):
    """Keep the original file name separate from the human-readable diagnostic."""

    def __init__(self, code: str, message: str, *, filename: str):
        super().__init__(message)
        self.code = code
        self.filename = filename


class Cancelled(Exception):
    """Leave the current guided action and return to the main menu."""


class RuntimeExecutionError(NewPatError):
    """Raised when Docker or a scientific command fails."""

    def __init__(self, *args, code: str | None = None):
        super().__init__(*args)
        if code is not None:
            self.code = code


class RuntimeInterruptedError(RuntimeExecutionError):
    """The runtime stopped during execution without a user cancellation request."""


def run_error_record(exc: BaseException) -> dict[str, str]:
    """Keep the original diagnostic alongside language-independent presentation data."""
    record = {"type": type(exc).__name__, "message": str(exc)}
    if isinstance(exc, KeyboardInterrupt):
        record["code"] = "interrupted"
    elif isinstance(exc, NewPatError) and isinstance(getattr(exc, "code", None), str):
        record["code"] = exc.code
    if isinstance(exc, InputValidationError):
        record["filename"] = exc.filename
    return record
