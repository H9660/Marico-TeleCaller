"""Error envelope (api_design §12) and correlation IDs (NFR-34)."""

from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.config import Settings
from app.core.errors import AppError
from app.main import create_app

ENVELOPE_KEYS = {"code", "message", "retryable", "details", "correlation_id"}


def _app_with_probe_routes(settings: Settings) -> TestClient:
    app = create_app(settings)

    class Body(BaseModel):
        quantity: int

    @app.get("/probe/business-error")
    def business_error():
        raise AppError(
            "INSUFFICIENT_STOCK",
            "Requested quantity exceeds available distributor stock.",
            http_status=409,
            details={"sku_id": "P001", "requested_quantity": 15, "available_quantity": 12},
        )

    @app.get("/probe/crash")
    def crash():
        raise RuntimeError("boom")

    @app.post("/probe/validate")
    def validate(body: Body):
        return body

    return TestClient(app, raise_server_exceptions=False)


def test_business_error_uses_standard_envelope(test_settings):
    client = _app_with_probe_routes(test_settings)
    response = client.get("/probe/business-error")

    assert response.status_code == 409
    error = response.json()["error"]
    assert set(error) == ENVELOPE_KEYS
    assert error["code"] == "INSUFFICIENT_STOCK"
    assert error["retryable"] is False
    assert error["details"]["available_quantity"] == 12
    assert error["correlation_id"] == response.headers["X-Correlation-ID"]


def test_unhandled_error_is_retryable_internal_error_with_correlation_id(test_settings):
    client = _app_with_probe_routes(test_settings)
    response = client.get("/probe/crash")

    assert response.status_code == 500
    error = response.json()["error"]
    assert set(error) == ENVELOPE_KEYS
    assert error["code"] == "INTERNAL_ERROR"
    assert error["retryable"] is True
    assert "boom" not in error["message"]  # internals are not leaked
    assert error["correlation_id"] == response.headers["X-Correlation-ID"]


def test_validation_error_does_not_echo_input(test_settings):
    client = _app_with_probe_routes(test_settings)
    response = client.post("/probe/validate", json={"quantity": "SECRET-VALUE"})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "INVALID_REQUEST"
    assert "SECRET-VALUE" not in response.text


def test_unknown_route_returns_envelope(client):
    response = client.get("/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_correlation_id_is_generated_when_absent(client):
    response = client.get("/does-not-exist")
    assert response.headers["X-Correlation-ID"].startswith("TRACE_")


def test_safe_inbound_correlation_id_is_echoed(client):
    response = client.get("/does-not-exist", headers={"X-Correlation-ID": "provider-call-abc"})
    assert response.headers["X-Correlation-ID"] == "provider-call-abc"


def test_unsafe_inbound_correlation_id_is_replaced(client):
    response = client.get("/does-not-exist", headers={"X-Correlation-ID": "bad id\twith spaces"})
    assert response.headers["X-Correlation-ID"].startswith("TRACE_")
