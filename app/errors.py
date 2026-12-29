class JobCancelled(Exception):
    """Raised inside the worker when the user cancels a running job."""


class RetrievalError(Exception):
    """Media could not be retrieved or used. `code` is a sanitized error code."""

    def __init__(self, code: str, message: str, chargeable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.chargeable = chargeable


class ApiError(Exception):
    """An error returned to the client as JSON: {"error": code, "message": message}."""

    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra
