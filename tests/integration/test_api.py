"""The contract endpoints, exactly as clients call them."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from jobqueue.api import create_app
from jobqueue.config import Settings
from jobqueue.handlers import build_registry
from tests.conftest import ADMIN_KEY


@pytest.fixture
def client(engine: Engine, settings: Settings) -> TestClient:
    app = create_app(settings=settings, engine=engine, registry=build_registry(settings))
    return TestClient(app)


def admin_headers() -> dict[str, str]:
    return {"X-Admin-Key": ADMIN_KEY}


def new_client_key(client: TestClient, namespace: str) -> dict[str, str]:
    response = client.post("/admin/keys", json={"namespace": namespace}, headers=admin_headers())
    assert response.status_code == 201
    return {"X-API-Key": response.json()["api_key"]}


def body(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"job_name": "noop", "payload": {"a": 1}}
    data.update(overrides)
    return data


def test_submit_requires_an_idempotency_key(client: TestClient) -> None:
    headers = new_client_key(client, "acme")
    response = client.post("/jobs", json=body(), headers=headers)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "missing_idempotency_key"


def test_submit_then_replay_then_conflict(client: TestClient) -> None:
    headers = {**new_client_key(client, "acme"), "Idempotency-Key": "order-42"}
    created = client.post("/jobs", json=body(), headers=headers)
    assert created.status_code == 201
    job_id = created.json()["id"]

    replay = client.post("/jobs", json=body(), headers=headers)
    assert replay.status_code == 200
    assert replay.json()["id"] == job_id

    changed = client.post("/jobs", json=body(payload={"a": 2}), headers=headers)
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "idempotency_conflict"


def test_unknown_job_name_is_refused(client: TestClient) -> None:
    headers = {**new_client_key(client, "acme"), "Idempotency-Key": "k"}
    response = client.post("/jobs", json=body(job_name="does_not_exist"), headers=headers)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_job_name"


def test_oversized_payload_is_refused(client: TestClient) -> None:
    headers = {**new_client_key(client, "acme"), "Idempotency-Key": "big"}
    response = client.post("/jobs", json=body(payload={"blob": "x" * 70_000}), headers=headers)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


def test_wrong_key_gets_the_same_answer_as_an_unknown_one(client: TestClient) -> None:
    unknown = client.get(
        "/jobs/00000000-0000-0000-0000-000000000000", headers={"X-API-Key": "jqk_nope"}
    )
    missing = client.get("/jobs/00000000-0000-0000-0000-000000000000")
    assert unknown.status_code == missing.status_code == 401
    assert unknown.json() == missing.json()
    assert unknown.json()["error"]["code"] == "invalid_api_key"


def test_status_is_visible_only_inside_the_namespace(client: TestClient) -> None:
    acme = new_client_key(client, "acme")
    globex = new_client_key(client, "globex")
    created = client.post("/jobs", json=body(), headers={**acme, "Idempotency-Key": "p"})
    job_id = created.json()["id"]
    assert client.get(f"/jobs/{job_id}", headers=acme).status_code == 200
    assert client.get(f"/jobs/{job_id}", headers=globex).status_code == 404


def test_cancel_and_operator_retry(client: TestClient) -> None:
    headers = new_client_key(client, "acme")
    job = client.post("/jobs", json=body(), headers={**headers, "Idempotency-Key": "c"}).json()
    cancelled = client.post(f"/jobs/{job['id']}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    refused = client.post(
        f"/jobs/{job['id']}/retry", json={"expected_version": 0}, headers=admin_headers()
    )
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "invalid_state"


def test_admin_routes_need_the_admin_key(client: TestClient) -> None:
    response = client.post("/admin/keys", json={"namespace": "x"}, headers={"X-Admin-Key": "wrong"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_admin_key"


def test_revoked_key_stops_working_immediately(client: TestClient) -> None:
    created = client.post("/admin/keys", json={"namespace": "acme"}, headers=admin_headers()).json()
    key_headers = {"X-API-Key": created["api_key"]}
    assert client.get("/stats", headers=key_headers).status_code == 200
    revoked = client.post(f"/admin/keys/{created['key_id']}/revoke", headers=admin_headers())
    assert revoked.status_code == 200
    assert client.get("/stats", headers=key_headers).status_code == 401


def test_stats_scopes(client: TestClient) -> None:
    headers = new_client_key(client, "acme")
    client.post("/jobs", json=body(), headers={**headers, "Idempotency-Key": "s"})
    client_view = client.get("/stats", headers=headers).json()
    assert "system" not in client_view
    assert client_view["counts"]["queued"] == 1
    admin_view = client.get("/stats", headers=admin_headers()).json()
    assert "live_workers" in admin_view["system"]


def test_health_endpoints(client: TestClient) -> None:
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200
