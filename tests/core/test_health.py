import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


@pytest.mark.db
def test_healthz_reports_database_ok(db_client):
    response = db_client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_healthz_reports_unreachable_database_as_503():
    # Port 1 on localhost refuses connections immediately.
    settings = Settings(
        _env_file=None,  # the developer's .env (e.g. a half-set brain) must not leak in
        database_url="postgresql+psycopg://x:x@127.0.0.1:1/none?connect_timeout=2",
        log_level="WARNING",
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/healthz")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "unavailable"}
