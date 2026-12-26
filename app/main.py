"""AirGuard API routes."""

import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated
from zoneinfo import ZoneInfo, available_timezones

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from psycopg.errors import UniqueViolation

from . import air
from .config import CORS_ORIGINS, TOKEN_TTL_HOURS
from .db import initialize, pool
from .schemas import Login, ProfilePatch, ReadingIn, SettingsPatch, Signup
from .security import CurrentUser, hash_password, make_token, verify_password

MAX_GAP_MINUTES = 10  # longest gap between readings that still counts as exposure
ALERT_REPEAT = timedelta(minutes=30)
TIMEZONES = available_timezones()


@asynccontextmanager
async def lifespan(_: FastAPI):
    pool.open()
    initialize()
    yield
    pool.close()


app = FastAPI(title="AirGuard API", version="2.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"])


def timezone_param(
    tz: Annotated[str, Query(description="IANA timezone, e.g. America/Los_Angeles")] = "UTC",
) -> ZoneInfo:
    if tz not in TIMEZONES:
        raise HTTPException(422, "tz must be an IANA timezone such as America/Los_Angeles")
    return ZoneInfo(tz)


Timezone = Annotated[ZoneInfo, Depends(timezone_param)]


# ── Helpers ────────────────────────────────────────────────────────────────
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def day_start(day: date, tz: ZoneInfo) -> datetime:
    # UTC, because comparing two datetimes that share a ZoneInfo ignores DST offsets.
    return datetime.combine(day, time(), tz).astimezone(timezone.utc)


def auth_response(user: dict) -> dict:
    return {
        "accessToken": make_token(user["id"]),
        "tokenType": "bearer",
        "expiresIn": TOKEN_TTL_HOURS * 3600,
        "user": {"id": user["id"], "name": user["name"], "email": user["email"]},
    }


def profile_json(user: dict) -> dict:
    return {
        "age": user["age"],
        "outdoorHours": user["outdoor_hours"],
        "maxDailyDose": air.max_daily_dose(user["age"], user["outdoor_hours"]),
    }


def settings_json(user: dict) -> dict:
    return {
        "sensitivity": user["sensitivity"],
        "threshold": air.SENSITIVITY_THRESHOLDS[user["sensitivity"]],
        "haptic": user["haptic"],
        "units": user["units"],
        "btConnected": user["device_connected"],
    }


def reading_json(row: dict) -> dict:
    return {
        "id": row["id"],
        "recordedAt": row["recorded_at"],
        "pm25": row["pm25"],
        "level": air.level_for(row["pm25"]),
        "heartRate": row["heart_rate"],
        "activity": air.activity_for(row["heart_rate"]),
        "doseRate": row["dose_rate"],
        "location": row["location"],
    }


def latest_reading(db, user_id: str) -> dict | None:
    return db.execute(
        "SELECT * FROM readings WHERE user_id = %s ORDER BY recorded_at DESC, id DESC LIMIT 1", (user_id,)
    ).fetchone()


def latest_battery(db, user_id: str) -> int | None:
    row = db.execute(
        "SELECT battery FROM readings WHERE user_id = %s AND battery IS NOT NULL"
        " ORDER BY recorded_at DESC, id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    return row["battery"] if row else None


def exposure_since(db, user_id: str, start: datetime) -> dict:
    """Dose (µg) and active hours since `start`: each reading covers the time since the previous one."""
    return db.execute(
        """
        WITH ordered AS (
          SELECT recorded_at, dose_rate, heart_rate,
                 LAG(recorded_at) OVER (ORDER BY recorded_at, id) AS previous
          FROM readings
          WHERE user_id = %(user)s AND recorded_at >= %(start)s - make_interval(mins => %(gap)s)
        ), spans AS (
          SELECT dose_rate, heart_rate,
                 LEAST(EXTRACT(EPOCH FROM recorded_at - GREATEST(previous, %(start)s)) / 60, %(gap)s)
                   ::double precision AS minutes
          FROM ordered WHERE recorded_at >= %(start)s AND previous IS NOT NULL
        )
        SELECT COALESCE(SUM(dose_rate * minutes), 0) AS dose,
               COALESCE(SUM(minutes) FILTER (WHERE heart_rate > 70), 0) / 60 AS active_hours
        FROM spans
        """,
        {"user": user_id, "start": start, "gap": MAX_GAP_MINUTES},
    ).fetchone()


def hourly_stats(db, user_id: str, start: datetime, end: datetime, tz: ZoneInfo) -> list[dict]:
    """Per-hour totals; `hour` is the start of the hour in the caller's timezone."""
    rows = db.execute(
        """
        SELECT date_trunc('hour', recorded_at, %s) AS hour, SUM(pm25) AS total, COUNT(*) AS n, MAX(pm25) AS peak
        FROM readings WHERE user_id = %s AND recorded_at >= %s AND recorded_at < %s
        GROUP BY 1 ORDER BY 1
        """,
        (tz.key, user_id, start, end),
    ).fetchall()
    return [{**row, "hour": row["hour"].astimezone(tz)} for row in rows]


def average(rows: list[dict]) -> float | None:
    count = sum(row["n"] for row in rows)
    return round(sum(row["total"] for row in rows) / count, 1) if count else None


def day_chart(rows: list[dict]) -> list[dict]:
    """24 points, 00:00 to 23:00, in the frontend's { hour, pm25 } chart format."""
    return [
        {"hour": f"{hour:02d}:00", "pm25": average([row for row in rows if row["hour"].hour == hour])}
        for hour in range(24)
    ]


def alert_count(db, user: dict) -> int:
    return db.execute(
        "SELECT COUNT(*) AS n FROM alerts WHERE user_id = %s AND pm25 > %s",
        (user["id"], air.SENSITIVITY_THRESHOLDS[user["sensitivity"]]),
    ).fetchone()["n"]


def alert_json(row: dict, tz: ZoneInfo) -> dict:
    local = row["created_at"].astimezone(tz)
    days_ago = (datetime.now(tz).date() - local.date()).days
    if days_ago == 0:
        day = "Today"
    elif days_ago == 1:
        day = "Yesterday"
    elif 1 < days_ago < 7:
        day = f"{local:%A}"
    else:
        day = f"{local:%b} {local.day}, {local.year}"
    return {
        "id": row["id"],
        "timestamp": f"{local.hour % 12 or 12}:{local:%M %p}",
        "date": day,
        "createdAt": row["created_at"],
        "pm25": row["pm25"],
        "level": row["level"],
        "reason": row["reason"],
    }


def maybe_create_alert(db, user_id: str, sensitivity: str, reading: dict) -> dict | None:
    """Alert above the user's threshold, unless a recent alert already covered this level or worse."""
    pm25, recorded_at = reading["pm25"], reading["recorded_at"]
    if pm25 <= air.SENSITIVITY_THRESHOLDS[sensitivity]:
        return None
    covered = db.execute(
        "SELECT 1 FROM alerts WHERE user_id = %s AND created_at > %s AND created_at <= %s AND pm25 > %s LIMIT 1",
        (user_id, recorded_at - ALERT_REPEAT, recorded_at, air.level_floor(pm25)),
    ).fetchone()
    if covered:
        return None
    level = air.level_for(pm25)
    return db.execute(
        "INSERT INTO alerts (user_id, reading_id, created_at, pm25, level, reason)"
        " VALUES (%s, %s, %s, %s, %s, %s) RETURNING *",
        (user_id, reading["id"], recorded_at, pm25, level, air.ALERT_REASONS[level].format(sensitivity=sensitivity)),
    ).fetchone()


# ── Service ────────────────────────────────────────────────────────────────
@app.get("/health", tags=["service"])
def health() -> dict:
    # Deliberately skips the database so Render's frequent checks don't keep Neon awake.
    return {"status": "ok", "service": "airguard-api", "time": now_utc()}


# ── Auth ───────────────────────────────────────────────────────────────────
@app.post("/api/v1/auth/signup", status_code=201, tags=["auth"])
def signup(body: Signup) -> dict:
    user = {"id": secrets.token_urlsafe(18), "name": body.name, "email": body.email.lower()}
    password_hash = hash_password(body.password)
    try:
        with pool.connection() as db:
            db.execute(
                "INSERT INTO users (id, name, email, password_hash, created_at) VALUES (%s, %s, %s, %s, %s)",
                (user["id"], user["name"], user["email"], password_hash, now_utc()),
            )
            db.execute("INSERT INTO preferences (user_id, updated_at) VALUES (%s, %s)", (user["id"], now_utc()))
    except UniqueViolation:
        raise HTTPException(409, "An account with this email already exists") from None
    return auth_response(user)


@app.post("/api/v1/auth/login", tags=["auth"])
def login(body: Login) -> dict:
    with pool.connection() as db:
        user = db.execute("SELECT * FROM users WHERE email = %s", (body.email.lower(),)).fetchone()
    if not user or not verify_password(body.password, user["password_hash"]):
        raise HTTPException(401, "Email or password is incorrect")
    return auth_response(user)


# ── Account ────────────────────────────────────────────────────────────────
@app.get("/api/v1/me", tags=["account"])
def get_me(user: CurrentUser) -> dict:
    with pool.connection() as db:
        latest = latest_reading(db, user["id"])
        battery = latest_battery(db, user["id"])
    return {
        "user": {"id": user["id"], "name": user["name"], "email": user["email"]},
        "profile": profile_json(user),
        "settings": settings_json(user),
        "device": {
            "name": "AirBand Pro",
            "btConnected": user["device_connected"],
            "battery": battery,
            "lastSyncAt": latest["recorded_at"] if latest else None,
        },
    }


@app.patch("/api/v1/me/profile", tags=["account"])
def update_profile(body: ProfilePatch, user: CurrentUser) -> dict:
    changes = body.model_dump(exclude_unset=True)
    with pool.connection() as db:
        row = db.execute(
            "UPDATE preferences SET age = COALESCE(%s, age), outdoor_hours = COALESCE(%s, outdoor_hours),"
            " updated_at = %s WHERE user_id = %s RETURNING *",
            (changes.get("age"), changes.get("outdoorHours"), now_utc(), user["id"]),
        ).fetchone()
    return profile_json(row)


@app.patch("/api/v1/me/settings", tags=["account"])
def update_settings(body: SettingsPatch, user: CurrentUser) -> dict:
    changes = body.model_dump(exclude_unset=True)
    with pool.connection() as db:
        row = db.execute(
            "UPDATE preferences SET sensitivity = COALESCE(%s, sensitivity), haptic = COALESCE(%s, haptic),"
            " units = COALESCE(%s, units), device_connected = COALESCE(%s, device_connected),"
            " updated_at = %s WHERE user_id = %s RETURNING *",
            (
                changes.get("sensitivity"),
                changes.get("haptic"),
                changes.get("units"),
                changes.get("btConnected"),
                now_utc(),
                user["id"],
            ),
        ).fetchone()
        return {**settings_json(row), "alertCount": alert_count(db, {**user, **row})}


# ── Readings ───────────────────────────────────────────────────────────────
@app.post("/api/v1/readings", status_code=201, tags=["readings"])
def create_reading(body: ReadingIn, user: CurrentUser, tz: Timezone) -> dict:
    recorded_at = (body.recordedAt or now_utc()).astimezone(timezone.utc)
    if recorded_at > now_utc() + timedelta(minutes=5):
        raise HTTPException(422, "recordedAt is in the future")
    with pool.connection() as db:
        # Locking the row stops simultaneous readings from each raising the same alert.
        prefs = db.execute(
            "SELECT sensitivity, haptic FROM preferences WHERE user_id = %s FOR UPDATE", (user["id"],)
        ).fetchone()
        reading = db.execute(
            "INSERT INTO readings (user_id, recorded_at, pm25, heart_rate, dose_rate, battery, location)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *",
            (
                user["id"],
                recorded_at,
                body.pm25,
                body.heartRate,
                air.dose_rate(body.pm25, air.activity_for(body.heartRate)),
                body.battery,
                body.location,
            ),
        ).fetchone()
        alert = maybe_create_alert(db, user["id"], prefs["sensitivity"], reading)
    return {
        "reading": reading_json(reading),
        "alert": {**alert_json(alert, tz), "haptic": prefs["haptic"]} if alert else None,
    }


@app.get("/api/v1/dashboard", tags=["readings"])
def dashboard(user: CurrentUser, tz: Timezone) -> dict:
    today = datetime.now(tz).date()
    start, end = day_start(today, tz), day_start(today + timedelta(days=1), tz)
    with pool.connection() as db:
        latest = latest_reading(db, user["id"])
        exposure = exposure_since(db, user["id"], start)
        hourly = hourly_stats(db, user["id"], start, end, tz)
        alerts = alert_count(db, user)
    limit = air.max_daily_dose(user["age"], user["outdoor_hours"])
    dose = exposure["dose"]
    return {
        "userName": user["name"],
        "btConnected": user["device_connected"],
        "current": reading_json(latest) if latest else None,
        "exposure": {
            "cumDose": round(dose, 2),
            "maxDailyDose": limit,
            "remaining": round(max(0, limit - dose), 2),
            "percent": round(min(dose / limit, 1) * 100) if limit else 0,
            "activeHours": round(exposure["active_hours"], 1),
        },
        "hourly": day_chart(hourly),
        "alertCount": alerts,
    }


# ── History ────────────────────────────────────────────────────────────────
@app.get("/api/v1/history/24h", tags=["history"])
def history_24h(user: CurrentUser, tz: Timezone) -> list[dict]:
    now = datetime.now(tz)
    current_hour = now.replace(minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    start = current_hour - timedelta(hours=23)
    with pool.connection() as db:
        rows = hourly_stats(db, user["id"], start, current_hour + timedelta(hours=1), tz)
    by_hour = {row["hour"].astimezone(timezone.utc): row for row in rows}
    hours = [start + timedelta(hours=i) for i in range(24)]
    return [
        {
            "hour": f"{hour.astimezone(tz):%H}:00",
            "startsAt": hour,
            "pm25": average([by_hour[hour]]) if hour in by_hour else None,
        }
        for hour in hours
    ]


@app.get("/api/v1/history/7d", tags=["history"])
def history_7d(user: CurrentUser, tz: Timezone) -> list[dict]:
    today = datetime.now(tz).date()
    days = [today - timedelta(days=i) for i in range(6, -1, -1)]
    with pool.connection() as db:
        rows = hourly_stats(db, user["id"], day_start(days[0], tz), day_start(today + timedelta(days=1), tz), tz)
    result = []
    for day in days:
        day_rows = [row for row in rows if row["hour"].date() == day]
        avg = average(day_rows)
        result.append(
            {
                "day": f"{day:%a}",
                "date": day,
                "avg": avg,
                "peak": max((row["peak"] for row in day_rows), default=None),
                "level": air.level_for(avg) if avg is not None else None,
                "hourly": day_chart(day_rows),
            }
        )
    return result


# ── Alerts ─────────────────────────────────────────────────────────────────
@app.get("/api/v1/alerts", tags=["alerts"])
def list_alerts(
    user: CurrentUser,
    tz: Timezone,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    with pool.connection() as db:
        rows = db.execute(
            "SELECT * FROM alerts WHERE user_id = %s ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            (user["id"], limit, offset),
        ).fetchall()
        count = alert_count(db, user)
    return {
        "items": [alert_json(row, tz) for row in rows],
        "alertCount": count,
        "sensitivity": user["sensitivity"],
        "threshold": air.SENSITIVITY_THRESHOLDS[user["sensitivity"]],
    }
