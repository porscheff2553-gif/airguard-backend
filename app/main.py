"""AirGuard API: accounts, preferences, sensor readings, exposure history and alerts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, EmailStr, Field
from dotenv import load_dotenv


load_dotenv(Path(".env.local"), override=False)
DATABASE = Path(os.getenv("AIRGUARD_DATABASE", "./airguard.db"))
DATABASE_URL = os.getenv("DATABASE_URL")
SECRET_KEY = os.getenv("AIRGUARD_SECRET_KEY", "local-development-only-change-me")
TOKEN_TTL_HOURS = int(os.getenv("AIRGUARD_TOKEN_TTL_HOURS", "168"))
ORIGINS = [item.strip() for item in os.getenv("AIRGUARD_CORS_ORIGINS", "http://localhost:5173,http://localhost:4173").split(",") if item.strip()]
SENSITIVITY_LIMITS = {"conservative": 12.0, "standard": 35.4, "relaxed": 55.4}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PostgresConnection:
    """Small placeholder adapter so the API can use the same queries on SQLite and Postgres."""

    def __init__(self, connection):
        self.connection = connection

    def execute(self, query: str, params=()):
        return self.connection.execute(query.replace("?", "%s"), params)


@contextmanager
def connect():
    if DATABASE_URL:
        import psycopg
        from psycopg.rows import dict_row

        connection = psycopg.connect(DATABASE_URL, row_factory=dict_row)
        try:
            yield PostgresConnection(connection)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return

    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize() -> None:
    schema = """
        CREATE TABLE IF NOT EXISTS users (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS preferences (
          user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
          age INTEGER NOT NULL DEFAULT 34 CHECK(age BETWEEN 1 AND 120),
          outdoor_hours REAL NOT NULL DEFAULT 4 CHECK(outdoor_hours BETWEEN 0 AND 24),
          sensitivity TEXT NOT NULL DEFAULT 'standard' CHECK(sensitivity IN ('conservative','standard','relaxed')),
          haptic TEXT NOT NULL DEFAULT 'vibration' CHECK(haptic IN ('vibration','led','both')),
          device_connected INTEGER NOT NULL DEFAULT 0,
          updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS readings (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          recorded_at TEXT NOT NULL, pm25 REAL NOT NULL CHECK(pm25 >= 0 AND pm25 <= 2000),
          heart_rate INTEGER CHECK(heart_rate IS NULL OR (heart_rate BETWEEN 1 AND 300)),
          cumulative_dose REAL CHECK(cumulative_dose IS NULL OR cumulative_dose >= 0),
          source TEXT NOT NULL DEFAULT 'device'
        );
        CREATE INDEX IF NOT EXISTS idx_readings_user_time ON readings(user_id, recorded_at DESC);
        CREATE TABLE IF NOT EXISTS alerts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          reading_id INTEGER REFERENCES readings(id) ON DELETE SET NULL,
          created_at TEXT NOT NULL, pm25 REAL NOT NULL, level TEXT NOT NULL, reason TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_alerts_user_time ON alerts(user_id, created_at DESC);
        """
    with connect() as db:
        if DATABASE_URL:
            schema = schema.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
            schema = schema.replace("device_connected INTEGER NOT NULL DEFAULT 0", "device_connected BOOLEAN NOT NULL DEFAULT FALSE")
            schema = schema.replace("reading_id INTEGER REFERENCES", "reading_id BIGINT REFERENCES")
            for statement in schema.split(";"):
                if statement.strip():
                    db.execute(statement)
        else:
            db.executescript(schema)


initialize()
app = FastAPI(title="AirGuard API", version="1.0.0", description="Personal air-quality exposure monitoring API")
app.add_middleware(CORSMiddleware, allow_origins=ORIGINS, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)


class Signup(Credentials):
    name: str = Field(min_length=1, max_length=100)


class ProfileUpdate(BaseModel):
    age: int = Field(ge=1, le=120)
    outdoorHours: float = Field(ge=0, le=24)


class PreferencesUpdate(BaseModel):
    sensitivity: Literal["conservative", "standard", "relaxed"]
    haptic: Literal["vibration", "led", "both"]
    deviceConnected: bool


class ReadingInput(BaseModel):
    pm25: float = Field(ge=0, le=2000)
    heartRate: int | None = Field(default=None, ge=1, le=300)
    cumulativeDose: float | None = Field(default=None, ge=0)
    recordedAt: datetime | None = None
    source: str = Field(default="device", min_length=1, max_length=40)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{base64.urlsafe_b64encode(salt).decode()}${base64.urlsafe_b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_text, expected = stored.split("$", 1)
        actual = hash_password(password, base64.urlsafe_b64decode(salt_text.encode())).split("$", 1)[1]
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def make_token(user_id: str) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"sub": user_id, "exp": int((datetime.now(timezone.utc) + timedelta(hours=TOKEN_TTL_HOURS)).timestamp())}, separators=(",", ":")).encode()).rstrip(b"=").decode()
    signature = hmac.new(SECRET_KEY.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"


def current_user(authorization: Annotated[str | None, Header()] = None) -> dict:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token or "." not in token:
        raise HTTPException(status_code=401, detail="A valid bearer token is required")
    payload, signature = token.rsplit(".", 1)
    expected = base64.urlsafe_b64encode(hmac.new(SECRET_KEY.encode(), payload.encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    if not hmac.compare_digest(signature, expected):
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    try:
        decoded = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if decoded["exp"] < datetime.now(timezone.utc).timestamp():
            raise ValueError("expired")
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise HTTPException(status_code=401, detail="Invalid or expired token") from None
    with connect() as db:
        user = db.execute("SELECT id,name,email,created_at FROM users WHERE id=?", (decoded["sub"],)).fetchone()
    if not user:
        raise HTTPException(status_code=401, detail="Account no longer exists")
    return dict(user)


User = Annotated[dict, Depends(current_user)]


def auth_response(user: dict) -> dict:
    return {"accessToken": make_token(user["id"]), "tokenType": "bearer", "expiresIn": TOKEN_TTL_HOURS * 3600, "user": {"id": user["id"], "name": user["name"], "email": user["email"]}}


def pm_level(pm25: float) -> str:
    if pm25 <= 12: return "good"
    if pm25 <= 35.4: return "moderate"
    if pm25 <= 55.4: return "sensitive"
    if pm25 <= 150.4: return "unhealthy"
    if pm25 <= 250.4: return "very-unhealthy"
    return "hazardous"


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "airguard-api", "time": now_iso()}


@app.post("/api/v1/auth/signup", status_code=status.HTTP_201_CREATED)
def signup(body: Signup) -> dict:
    email = str(body.email).strip().lower()
    user_id = secrets.token_urlsafe(18)
    created = now_iso()
    try:
        with connect() as db:
            db.execute("INSERT INTO users(id,name,email,password_hash,created_at) VALUES(?,?,?,?,?)", (user_id, body.name.strip(), email, hash_password(body.password), created))
            db.execute("INSERT INTO preferences(user_id,updated_at) VALUES(?,?)", (user_id, created))
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="An account with this email already exists") from None
    return auth_response({"id": user_id, "name": body.name.strip(), "email": email})


@app.post("/api/v1/auth/login")
def login(body: Credentials) -> dict:
    with connect() as db:
        row = db.execute("SELECT id,name,email,password_hash FROM users WHERE email=?", (str(body.email).strip().lower(),)).fetchone()
    if not row or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Email or password is incorrect")
    return auth_response(dict(row))


@app.get("/api/v1/me")
def get_me(user: User) -> dict:
    with connect() as db:
        prefs = db.execute("SELECT age,outdoor_hours,sensitivity,haptic,device_connected,updated_at FROM preferences WHERE user_id=?", (user["id"],)).fetchone()
    return {"user": user, "profile": {"age": prefs["age"], "outdoorHours": prefs["outdoor_hours"]}, "preferences": {"sensitivity": prefs["sensitivity"], "haptic": prefs["haptic"], "deviceConnected": bool(prefs["device_connected"])}}


@app.put("/api/v1/me/profile")
def update_profile(body: ProfileUpdate, user: User) -> dict:
    with connect() as db:
        db.execute("UPDATE preferences SET age=?,outdoor_hours=?,updated_at=? WHERE user_id=?", (body.age, body.outdoorHours, now_iso(), user["id"]))
    return {"age": body.age, "outdoorHours": body.outdoorHours}


@app.put("/api/v1/me/preferences")
def update_preferences(body: PreferencesUpdate, user: User) -> dict:
    with connect() as db:
        connected = body.deviceConnected if DATABASE_URL else int(body.deviceConnected)
        db.execute("UPDATE preferences SET sensitivity=?,haptic=?,device_connected=?,updated_at=? WHERE user_id=?", (body.sensitivity, body.haptic, connected, now_iso(), user["id"]))
    return {"sensitivity": body.sensitivity, "haptic": body.haptic, "deviceConnected": body.deviceConnected}


@app.post("/api/v1/readings", status_code=status.HTTP_201_CREATED)
def create_reading(body: ReadingInput, user: User) -> dict:
    recorded = (body.recordedAt or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    with connect() as db:
        insert = "INSERT INTO readings(user_id,recorded_at,pm25,heart_rate,cumulative_dose,source) VALUES(?,?,?,?,?,?)"
        values = (user["id"], recorded, body.pm25, body.heartRate, body.cumulativeDose, body.source)
        if DATABASE_URL:
            reading_id = db.execute(insert + " RETURNING id", values).fetchone()["id"]
        else:
            reading_id = db.execute(insert, values).lastrowid
        prefs = db.execute("SELECT sensitivity FROM preferences WHERE user_id=?", (user["id"],)).fetchone()
        threshold = SENSITIVITY_LIMITS[prefs["sensitivity"]]
        if body.pm25 > threshold:
            db.execute("INSERT INTO alerts(user_id,reading_id,created_at,pm25,level,reason) VALUES(?,?,?,?,?,?)", (user["id"], reading_id, recorded, body.pm25, pm_level(body.pm25), f"PM2.5 exceeded your {prefs['sensitivity']} alert threshold ({threshold:g} µg/m³)"))
    return {"id": reading_id, "recordedAt": recorded, "pm25": body.pm25, "heartRate": body.heartRate, "cumulativeDose": body.cumulativeDose, "level": pm_level(body.pm25)}


@app.get("/api/v1/readings/latest")
def latest_reading(user: User) -> dict:
    with connect() as db:
        row = db.execute("SELECT id,recorded_at,pm25,heart_rate,cumulative_dose,source FROM readings WHERE user_id=? ORDER BY recorded_at DESC,id DESC LIMIT 1", (user["id"],)).fetchone()
    if not row:
        return {"reading": None}
    return {"reading": {"id": row["id"], "recordedAt": row["recorded_at"], "pm25": row["pm25"], "heartRate": row["heart_rate"], "cumulativeDose": row["cumulative_dose"], "source": row["source"], "level": pm_level(row["pm25"])}}


@app.get("/api/v1/readings")
def list_readings(user: User, start: datetime | None = None, end: datetime | None = None, limit: int = Query(default=500, ge=1, le=5000), offset: int = Query(default=0, ge=0)) -> dict:
    clauses, values = ["user_id=?"], [user["id"]]
    if start:
        clauses.append("recorded_at>=?"); values.append(start.astimezone(timezone.utc).isoformat())
    if end:
        clauses.append("recorded_at<=?"); values.append(end.astimezone(timezone.utc).isoformat())
    with connect() as db:
        rows = db.execute(f"SELECT id,recorded_at,pm25,heart_rate,cumulative_dose,source FROM readings WHERE {' AND '.join(clauses)} ORDER BY recorded_at DESC LIMIT ? OFFSET ?", (*values, limit, offset)).fetchall()
    return {"items": [{"id": r["id"], "recordedAt": r["recorded_at"], "pm25": r["pm25"], "heartRate": r["heart_rate"], "cumulativeDose": r["cumulative_dose"], "source": r["source"], "level": pm_level(r["pm25"])} for r in rows], "limit": limit, "offset": offset}


@app.get("/api/v1/dashboard")
def dashboard(user: User) -> dict:
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    with connect() as db:
        latest = db.execute("SELECT recorded_at,pm25,heart_rate,cumulative_dose FROM readings WHERE user_id=? ORDER BY recorded_at DESC,id DESC LIMIT 1", (user["id"],)).fetchone()
        stats = db.execute("SELECT AVG(pm25) avg_pm25,MAX(pm25) peak_pm25,COUNT(*) reading_count,MAX(cumulative_dose) dose FROM readings WHERE user_id=? AND recorded_at>=?", (user["id"], since)).fetchone()
        prefs = db.execute("SELECT sensitivity,age,outdoor_hours FROM preferences WHERE user_id=?", (user["id"],)).fetchone()
        alert_count = db.execute("SELECT COUNT(*) AS count FROM alerts WHERE user_id=? AND created_at>=?", (user["id"], since)).fetchone()["count"]
    max_dose = 252 * (prefs["outdoor_hours"] / 24) * (0.8 if prefs["age"] < 18 or prefs["age"] >= 65 else 1)
    return {"latest": None if not latest else {"recordedAt": latest["recorded_at"], "pm25": latest["pm25"], "heartRate": latest["heart_rate"], "cumulativeDose": latest["cumulative_dose"], "level": pm_level(latest["pm25"])}, "last24Hours": {"averagePm25": stats["avg_pm25"], "peakPm25": stats["peak_pm25"], "readingCount": stats["reading_count"], "cumulativeDose": stats["dose"]}, "alertsLast24Hours": alert_count, "sensitivity": prefs["sensitivity"], "maxDailyDose": round(max_dose, 2)}


@app.get("/api/v1/alerts")
def list_alerts(user: User, limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0)) -> dict:
    with connect() as db:
        rows = db.execute("SELECT id,created_at,pm25,level,reason FROM alerts WHERE user_id=? ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", (user["id"], limit, offset)).fetchall()
    return {"items": [{"id": r["id"], "createdAt": r["created_at"], "pm25": r["pm25"], "level": r["level"], "reason": r["reason"]} for r in rows], "limit": limit, "offset": offset}
