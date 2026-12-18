# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP boundary. Serve with TLS for any live key."""
from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .common import API_VERSION, MAX_BODY, ApiError


def create_app(service, *, sandbox_only=False):
    app = FastAPI(title="Printer License API", version="2", docs_url=None,
                  redoc_url=None, openapi_url=None)

    @app.exception_handler(ApiError)
    def api_error(request, exc):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    def invalid_body(request, exc):
        return JSONResponse({"error": "Nieprawidłowe żądanie."}, status_code=400)

    @app.middleware("http")
    async def limit_body(request: Request, call_next):
        if request.method == "POST":
            # Require bounded bodies; do not accept chunked or unbounded uploads.
            length = request.headers.get("content-length")
            if length is None or not length.isascii() or not length.isdecimal():
                return JSONResponse({"error": "Wymagana długość żądania."}, status_code=411)
            if len(length) > 8 or int(length) > MAX_BODY:
                return JSONResponse({"error": "Żądanie za duże."}, status_code=413)
            if "transfer-encoding" in request.headers:
                return JSONResponse({"error": "Nieobsługiwane kodowanie żądania."}, status_code=400)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    def token(authorization):
        if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
            raise ApiError(401, "Wymagany klucz licencyjny.")
        key = authorization[7:]
        if sandbox_only and not key.startswith("PSC-S-"):
            raise ApiError(403, "Nieszyfrowany serwer przyjmuje wyłącznie klucze sandbox.")
        return key

    @app.get("/health")
    def health():
        if not service.healthy():
            return JSONResponse({"status": "unavailable", "api_version": API_VERSION}, status_code=503)
        return {"status": "ok", "api_version": API_VERSION}

    @app.get("/v2/balance")
    def balance(authorization: str | None = Header(default=None)):
        return service.balance(token(authorization))

    @app.post("/v2/prepare")
    def prepare(body: dict, authorization: str | None = Header(default=None)):
        return service.prepare(token(authorization), body)

    @app.post("/v2/authorize")
    def authorize(body: dict, authorization: str | None = Header(default=None)):
        return service.authorize(token(authorization), body)

    @app.post("/v2/report")
    def report(body: dict, authorization: str | None = Header(default=None)):
        return service.report(token(authorization), body)

    @app.post("/v2/operation")
    def operation(body: dict, authorization: str | None = Header(default=None)):
        return service.operation(token(authorization),body)

    @app.post("/v2/verification_plan")
    def verification_plan(body: dict, authorization: str | None = Header(default=None)):
        return service.verification_plan(token(authorization),body)

    @app.post("/v2/finalize")
    def finalize(body: dict, authorization: str | None = Header(default=None)):
        return service.finalize(token(authorization),body)

    return app
