"""Shared exception base for errors that should be shown to a user."""

from .i18n import translate


class KomiError(Exception):
    """Base class for expected, actionable Komi errors."""

    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        params: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.params = dict(params or {})

    def localized(self, language: str = "en") -> str:
        """Return the localized wrapper for this error when a catalog code exists."""
        if self.code is not None:
            return translate(language, self.code, **self.params)
        return str(self)
