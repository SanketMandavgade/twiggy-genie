class CommerceError(Exception):
    """A business rule said no. `code` is stable and machine-readable (the MCP tools reuse it);
    `details` carry the numbers a caller needs to explain the refusal."""

    def __init__(self, code: str, message: str, status: int = 409, **details):
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details

    def as_body(self) -> dict:
        return {"code": self.code, "message": self.message, **self.details}
