from datetime import datetime, timedelta, timezone

import pytest

from app import air

V1 = "/api/v1"


def post(account, pm25, at=None, **extra):
    api, headers = account
    body = {"pm25": pm25, **extra}
    if at:
        body["recordedAt"] = at.isoformat()
    response = api.post(f"{V1}/readings", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def get(account, path, **params):
    api, headers = account
    response = api.get(V1 + path, headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_auth(api):
    body = {"name": " Ana ", "email": "Ana@Example.com", "password": "secret1"}
    created = api.post(f"{V1}/auth/signup", json=body)
    assert created.status_code == 201 and created.json()["user"]["name"] == "Ana"
    assert api.post(f"{V1}/auth/signup", json=body).status_code == 409
    login = {"email": "ana@example.com", "password": "secret1"}
    assert api.post(f"{V1}/auth/login", json=login).status_code == 200
    assert api.post(f"{V1}/auth/login", json={**login, "password": "wrong-one"}).status_code == 401
    assert api.post(f"{V1}/auth/login", json={**login, "password": "short"}).status_code == 422


@pytest.mark.parametrize("token", ["", "x", "a.b", ".", "é.é"])
def test_bad_tokens(api, token):
    headers = {"Authorization": f"Bearer {token}".encode()}
    assert api.get(f"{V1}/me", headers=headers).status_code == 401
    assert api.get(f"{V1}/me").status_code == 401


def test_new_account(account):
    me = get(account, "/me")
    assert me["profile"] == {"age": 34, "outdoorHours": 4, "maxDailyDose": 42}
    assert me["settings"]["threshold"] == 35.4
    assert me["device"] == {"name": "AirBand Pro", "btConnected": False, "battery": None, "lastSyncAt": None}
    home = get(account, "/dashboard")
    assert home["current"] is None and home["exposure"]["cumDose"] == 0 and len(home["hourly"]) == 24
    assert [d["avg"] for d in get(account, "/history/7d")] == [None] * 7


def test_profile_and_settings(account):
    api, headers = account
    # The frontend keeps profile fields as strings.
    profile = api.patch(f"{V1}/me/profile", json={"age": "70", "outdoorHours": "0"}, headers=headers).json()
    assert profile == {"age": 70, "outdoorHours": 0, "maxDailyDose": 0}
    assert get(account, "/dashboard")["exposure"]["percent"] == 0
    assert api.patch(f"{V1}/me/profile", json={"age": 0}, headers=headers).status_code == 422
    settings = api.patch(f"{V1}/me/settings", json={"btConnected": True}, headers=headers).json()
    assert settings["btConnected"] is True and settings["haptic"] == "vibration"
    settings = api.patch(f"{V1}/me/settings", json={"units": "imperial", "haptic": "both"}, headers=headers).json()
    assert settings["btConnected"] is True and settings["units"] == "imperial"
    assert api.patch(f"{V1}/me/settings", json={"haptic": None}, headers=headers).status_code == 422


def test_dose_uses_time_between_readings(account):
    from app.db import pool
    from app.main import exposure_since

    base = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
    # Sent out of order. Gaps: 5 min, then 60 min (capped at 10).
    for minutes in (65, 0, 5):
        post(account, 100, base + timedelta(minutes=minutes), heartRate=120)
    user_id = get(account, "/me")["user"]["id"]
    with pool.connection() as db:
        full = exposure_since(db, user_id, base - timedelta(hours=1))
        clipped = exposure_since(db, user_id, base + timedelta(minutes=2))
    assert full["dose"] == pytest.approx(100 * 30 * 0.0007 * 15)
    assert full["active_hours"] == pytest.approx(0.25)
    assert clipped["dose"] == pytest.approx(100 * 30 * 0.0007 * 13)


def test_dashboard_and_history(account):
    now = datetime.now(timezone.utc)
    post(account, 20, now, heartRate=74, battery=81, location="Mission District, SF")
    post(account, 40, now)
    post(account, 90, now - timedelta(days=2))
    for tz in ("UTC", "Asia/Kolkata", "America/Los_Angeles"):
        home = get(account, "/dashboard", tz=tz)
        assert [p["pm25"] for p in home["hourly"] if p["pm25"] is not None] == [30]
        day = get(account, "/history/24h", tz=tz)
        assert len(day) == 24 and day[-1]["pm25"] == 30
        week = get(account, "/history/7d", tz=tz)
        assert (week[-1]["avg"], week[-1]["peak"], week[-1]["level"]) == (30, 40, "moderate")
        assert week[-3]["avg"] == 90
    assert get(account, "/me")["device"]["battery"] == 81


def test_alerts(account):
    api, headers = account
    now = datetime.now(timezone.utc)
    at = lambda minutes: now - timedelta(minutes=minutes)  # noqa: E731
    assert post(account, 35.4, at(60))["alert"] is None
    assert post(account, 40, at(55))["alert"]["level"] == "sensitive"
    assert post(account, 41, at(50))["alert"] is None  # same level, too soon
    assert post(account, 62.1, at(45))["alert"]["level"] == "unhealthy"  # worse
    assert post(account, 45, at(40))["alert"] is None  # better
    assert post(account, 70, at(10))["alert"] is not None  # reminder after 30 min
    alerts = get(account, "/alerts")
    assert [a["pm25"] for a in alerts["items"]] == [70, 62.1, 40] and alerts["alertCount"] == 3
    relaxed = api.patch(f"{V1}/me/settings", json={"sensitivity": "relaxed"}, headers=headers).json()
    assert relaxed["alertCount"] == get(account, "/dashboard")["alertCount"] == 2


def test_accounts_are_isolated(api, account):
    post(account, 100)
    body = {"name": "Other", "email": "other@example.com", "password": "secret1"}
    token = api.post(f"{V1}/auth/signup", json=body).json()["accessToken"]
    other = (api, {"Authorization": f"Bearer {token}"})
    assert get(other, "/alerts")["items"] == [] and get(other, "/dashboard")["current"] is None


def test_input_validation(account):
    api, headers = account
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    for body in ({"pm25": -1}, {"pm25": 5, "recordedAt": future}, {"pm25": 5, "recordedAt": "2026-01-01T00:00:00"}):
        assert api.post(f"{V1}/readings", json=body, headers=headers).status_code == 422
    for tz in ("Nope", "../etc/passwd"):
        assert api.get(f"{V1}/dashboard", params={"tz": tz}, headers=headers).status_code == 422


def test_cors(api):
    ask = {"Access-Control-Request-Method": "PATCH", "Access-Control-Request-Headers": "authorization"}
    ok = api.options(f"{V1}/me/settings", headers={"Origin": "http://localhost:8443", **ask})
    assert ok.headers["access-control-allow-origin"] == "http://localhost:8443"
    assert api.options(f"{V1}/me/settings", headers={"Origin": "https://evil.example", **ask}).status_code == 400


def test_rules_match_frontend():
    assert [air.level_for(v) for v in (12, 12.1, 35.4, 55.4, 150.4, 250.4, 251)] == [
        "good", "moderate", "moderate", "sensitive", "unhealthy", "very-unhealthy", "hazardous",
    ]
    assert air.dose_rate(14.2, "resting") == 0.075
    assert air.max_daily_dose(17, 24) == 201.6
