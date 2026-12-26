"""Tests need a disposable Postgres in TEST_DATABASE_URL. Its AirGuard tables are wiped."""

import os
import uuid

import pytest

if not os.getenv("TEST_DATABASE_URL"):
    pytest.exit("Set TEST_DATABASE_URL to a disposable Postgres database (never production).", 1)
os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
os.environ["AIRGUARD_SECRET_KEY"] = "test-secret"
os.environ["AIRGUARD_CORS_ORIGINS"] = "http://localhost:8443"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import pool  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def api():
    with TestClient(app) as client:
        with pool.connection() as db:
            db.execute("TRUNCATE users CASCADE")
        yield client


@pytest.fixture
def account(api):
    """(client, auth headers) for a new user."""
    body = {"name": "Jordan Lee", "email": f"{uuid.uuid4().hex}@example.com", "password": "secret1"}
    token = api.post("/api/v1/auth/signup", json=body).json()["accessToken"]
    return api, {"Authorization": f"Bearer {token}"}
