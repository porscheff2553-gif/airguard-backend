"""Settings, read from the environment (or .env.local in development)."""

import os

from dotenv import load_dotenv

load_dotenv(".env.local", override=False)


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set. See .env.example.")
    return value


DATABASE_URL = _required("DATABASE_URL")
SECRET_KEY = _required("AIRGUARD_SECRET_KEY")
TOKEN_TTL_HOURS = int(os.getenv("AIRGUARD_TOKEN_TTL_HOURS", "168"))
CORS_ORIGINS = [
    origin.strip().rstrip("/")
    for origin in os.getenv("AIRGUARD_CORS_ORIGINS", "http://localhost:8443,http://127.0.0.1:8443").split(",")
    if origin.strip()
]
