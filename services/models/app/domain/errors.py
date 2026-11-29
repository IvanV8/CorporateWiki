class GatewayError(Exception):
    def __init__(self, status: int, code: str, detail: str, retry_after: int | None = None):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.retry_after = retry_after


class ProviderError(Exception):
    def __init__(self, retryable: bool, detail: str = "Runtime request failed"):
        super().__init__(detail)
        self.retryable = retryable


def unavailable():
    return GatewayError(503, "MODEL_UNAVAILABLE", "No configured model is available", 30)
