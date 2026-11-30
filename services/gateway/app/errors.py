from http import HTTPStatus

from fastapi.responses import JSONResponse


class GatewayError(Exception):
    def __init__(self, status: int, code: str, headers: dict | None = None):
        self.status, self.code, self.headers = status, code, headers


class UpstreamProblem(Exception):
    def __init__(self, response):
        self.response = response


def problem(status: int, code: str, trace_id: str = "", headers: dict | None = None):
    return JSONResponse(
        {"type": f"https://errors.internal/{code.lower()}",
         "title": HTTPStatus(status).phrase, "status": status,
         "code": code, "trace_id": trace_id},
        status_code=status, media_type="application/problem+json", headers=headers,
    )
