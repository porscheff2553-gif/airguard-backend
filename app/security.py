"""Password hashing and signed bearer tokens."""

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import SECRET_KEY, TOKEN_TTL_HOURS
from .db import pool

bearer = HTTPBearer(auto_error=False)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{base64.urlsafe_b64encode(salt).decode()}${base64.urlsafe_b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    salt = base64.urlsafe_b64decode(stored.split("$", 1)[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


def _sign(payload: str) -> str:
    digest = hmac.new(SECRET_KEY.encode(), payload.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def make_token(user_id: str) -> str:
    claims = {"sub": user_id, "exp": int(time.time()) + TOKEN_TTL_HOURS * 3600}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"{payload}.{_sign(payload)}"


def current_user(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> dict:
    denied = HTTPException(401, "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    if credentials is None:
        raise denied
    payload, _, signature = credentials.credentials.rpartition(".")
    if not hmac.compare_digest(signature.encode(), _sign(payload).encode()):
        raise denied
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if claims["exp"] < time.time():
        raise denied
    with pool.connection() as db:
        user = db.execute(
            "SELECT u.id, u.name, u.email, p.* FROM users u JOIN preferences p ON p.user_id = u.id WHERE u.id = %s",
            (claims["sub"],),
        ).fetchone()
    if not user:
        raise denied
    return user


CurrentUser = Annotated[dict, Depends(current_user)]
