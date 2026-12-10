"""HTTP API: contract endpoints, operator endpoints, health.

The API only writes rows. It never runs handlers.
"""

from __future__ import annotations

import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import Body, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError

from jobqueue import auth, repo, stats
from jobqueue.config import Settings, load_settings
from jobqueue.db import make_engine
from jobqueue.errors import ApiError
from jobqueue.fingerprint import request_fingerprint
from jobqueue.handlers import Registry, build_registry

MAX_PAYLOAD_BYTES = 64 * 1024
MAX_RUN_AHEAD = timedelta(days=365)
MAX_IDEMPOTENCY_KEY = 255


class SubmitBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_name: str = Field(min_length=1, max_length=100)
    payload: dict[str, Any]
    priority: int = Field(default=0, ge=-1000, le=1000)
    run_at: datetime | None = None


class RetryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)


class NewKeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    namespace: str = Field(min_length=1, max_length=64)


def _public(job: dict[str, Any]) -> dict[str, Any]:
    def iso(value: Any) -> str | None:
        return None if value is None else value.isoformat()

    return {
        "id": str(job["id"]),
        "job_name": job["job_name"],
        "status": job["status"],
        "priority": job["priority"],
        "run_at": iso(job["run_at"]),
        "attempt": job["attempt"],
        "max_attempts": job["max_attempts"],
        "result": job["result"],
        "last_error": job["last_error"],
        "created_at": iso(job["created_at"]),
        "finished_at": iso(job["finished_at"]),
    }


def _envelope(status: int, code: str, message: str, retry_after: int | None = None) -> JSONResponse:
    headers = {} if retry_after is None else {"Retry-After": str(retry_after)}
    body = {"error": {"code": code, "message": message, "retry_after_seconds": retry_after}}
    return JSONResponse(status_code=status, content=body, headers=headers)


def create_app(
    settings: Settings | None = None,
    engine: Engine | None = None,
    registry: Registry | None = None,
) -> FastAPI:
    cfg = settings if settings is not None else load_settings()
    db = engine if engine is not None else make_engine(cfg.database_url)
    types = registry if registry is not None else build_registry(cfg)

    app = FastAPI(title="Job Queue Service", version="1.0.0")

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return _envelope(exc.status, exc.code, exc.message, exc.retry_after)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _envelope(422, "invalid_request", "The request body is not valid JSON.")

    @app.exception_handler(OperationalError)
    async def _db_down(request: Request, exc: OperationalError) -> JSONResponse:
        return _envelope(503, "store_unavailable", "The database is unavailable.")

    def admin_supplied(request: Request) -> bool:
        supplied = request.headers.get("X-Admin-Key", "")
        if not cfg.admin_key or not supplied:
            return False
        return hmac.compare_digest(supplied.encode("utf-8"), cfg.admin_key.encode("utf-8"))

    def client_namespace(request: Request) -> str:
        key = request.headers.get("X-API-Key", "")
        namespace = auth.namespace_for_key(db, key) if key else None
        if namespace is None:
            raise ApiError(401, "invalid_api_key", "Missing, unknown or wrong API key.")
        return namespace

    def require_admin(request: Request) -> None:
        if not admin_supplied(request):
            raise ApiError(401, "invalid_admin_key", "Missing or wrong admin key.")

    # --- Contract endpoints ----------------------------------------------

    @app.post("/jobs", status_code=201)
    def submit(
        request: Request, body: Annotated[dict[str, Any] | None, Body()] = None
    ) -> JSONResponse:
        namespace = client_namespace(request)
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise ApiError(
                422, "missing_idempotency_key", "The Idempotency-Key header is required."
            )
        if len(key) > MAX_IDEMPOTENCY_KEY:
            raise ApiError(422, "invalid_request", "Idempotency-Key is too long.")
        try:
            parsed = SubmitBody.model_validate(body or {})
        except ValidationError as exc:
            raise ApiError(422, "invalid_request", exc.errors()[0]["msg"]) from exc
        job_type = types.get(parsed.job_name)
        if job_type is None:
            raise ApiError(
                422, "unknown_job_name", f"No handler is registered for {parsed.job_name}."
            )
        encoded = json.dumps(parsed.payload, separators=(",", ":")).encode("utf-8")
        if len(encoded) > MAX_PAYLOAD_BYTES:
            raise ApiError(413, "payload_too_large", "The payload is larger than 64 KB.")
        if parsed.run_at is not None:
            if parsed.run_at.tzinfo is None:
                raise ApiError(422, "invalid_request", "run_at must include a timezone.")
            if parsed.run_at > datetime.now(UTC) + MAX_RUN_AHEAD:
                raise ApiError(422, "invalid_request", "run_at may be at most 365 days ahead.")
        fingerprint = request_fingerprint(
            parsed.job_name, parsed.payload, parsed.priority, parsed.run_at
        )
        job, created = repo.submit(
            db,
            namespace=namespace,
            key=key,
            job_name=parsed.job_name,
            payload=parsed.payload,
            priority=parsed.priority,
            run_at=parsed.run_at,
            max_attempts=job_type.max_attempts,
            fingerprint=fingerprint,
        )
        if not created:
            if bytes(job["request_fingerprint"]) != fingerprint:
                raise ApiError(
                    409, "idempotency_conflict", "This key was used with a different request."
                )
            return JSONResponse(status_code=200, content=_public(job))
        return JSONResponse(status_code=201, content=_public(job))

    @app.get("/jobs/{job_id}")
    def get_job(job_id: str, request: Request) -> JSONResponse:
        namespace = client_namespace(request)
        job = repo.get_job(db, namespace, job_id)
        if job is None:
            raise ApiError(404, "job_not_found", "No such job.")
        return JSONResponse(content=_public(job))

    @app.get("/stats")
    def get_stats(request: Request) -> JSONResponse:
        if admin_supplied(request):
            return JSONResponse(content=stats.get_stats(db, None, admin=True))
        namespace = client_namespace(request)
        return JSONResponse(content=stats.get_stats(db, namespace, admin=False))

    # --- Operator endpoints ----------------------------------------------

    @app.post("/jobs/{job_id}/retry")
    def retry_job(
        job_id: str, request: Request, body: Annotated[dict[str, Any] | None, Body()] = None
    ) -> JSONResponse:
        require_admin(request)
        try:
            parsed = RetryBody.model_validate(body or {})
        except ValidationError as exc:
            raise ApiError(422, "invalid_request", exc.errors()[0]["msg"]) from exc
        job_type = None
        current = repo.get_job(db, None, job_id)
        if current is not None:
            job_type = types.get(str(current["job_name"]))
        budget = job_type.max_attempts if job_type is not None else 5
        job = repo.operator_retry(db, job_id, parsed.expected_version, budget)
        return JSONResponse(content=_public(job))

    @app.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str, request: Request) -> JSONResponse:
        if admin_supplied(request):
            job = repo.cancel(db, job_id, None)
        else:
            job = repo.cancel(db, job_id, client_namespace(request))
        return JSONResponse(content=_public(job))

    @app.post("/admin/keys", status_code=201)
    def create_key(
        request: Request, body: Annotated[dict[str, Any] | None, Body()] = None
    ) -> JSONResponse:
        require_admin(request)
        try:
            parsed = NewKeyBody.model_validate(body or {})
        except ValidationError as exc:
            raise ApiError(422, "invalid_request", exc.errors()[0]["msg"]) from exc
        key_id, secret = auth.create_key(db, parsed.namespace)
        return JSONResponse(
            status_code=201,
            content={"key_id": key_id, "namespace": parsed.namespace, "api_key": secret},
        )

    @app.post("/admin/keys/{key_id}/revoke")
    def revoke_key(key_id: str, request: Request) -> JSONResponse:
        require_admin(request)
        if not auth.revoke_key(db, key_id):
            raise ApiError(404, "job_not_found", "No such key.")
        return JSONResponse(content={"key_id": key_id, "revoked": True})

    # --- Health ------------------------------------------------------------

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        return JSONResponse(content={"status": "ok"})

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        with db.connect() as conn:
            conn.execute(text("SELECT 1"))
        return JSONResponse(content={"status": "ready"})

    return app
