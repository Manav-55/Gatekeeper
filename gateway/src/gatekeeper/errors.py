from __future__ import annotations


class GatewayError(Exception):
    """An error that is returned to the client in OpenAI's error envelope."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        type_: str = "invalid_request_error",
        headers: dict[str, str] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.type = type_
        self.headers = headers or {}
        # filled in by the failover layer so the request log can show every attempt
        self.attempts: list[dict] | None = None

    def body(self) -> dict:
        return {"error": {"message": self.message, "type": self.type, "code": self.code}}
