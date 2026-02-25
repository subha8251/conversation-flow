"""
Auth routes — token issuance.

POST /api/auth/token
    Body: {"user_id": "...", "password": "..."}
    Returns: {"token": "...", "expires_in": <seconds>}

In this demo implementation the password is compared against a hardcoded
value loaded from the PASSWORD_SECRET env var. In production, replace this
with a proper password hash check (bcrypt/argon2) against the users table.
"""

import os
from src.server import Router, ok, error
from src.routes.auth import create_token, TOKEN_TTL, AuthError
from src.database import get_conn, close_conn

router = Router()

# Demo: single shared password from env. Replace with per-user hashed passwords.
_DEMO_PASSWORD = os.environ.get("USER_PASSWORD", "demo-password")

MAX_ID_LEN = 128
MAX_PW_LEN  = 256


@router.post("/token")
def issue_token(req):
    body = req.body or {}
    user_id  = (body.get("user_id") or "").strip()
    password = (body.get("password") or "").strip()

    if not user_id:
        return error("'user_id' is required")
    if len(user_id) > MAX_ID_LEN:
        return error(f"'user_id' too long (max {MAX_ID_LEN} chars)")
    if not password:
        return error("'password' is required")
    if len(password) > MAX_PW_LEN:
        return error(f"'password' too long (max {MAX_PW_LEN} chars)")

    # Verify user exists
    conn = get_conn()
    user = conn.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone()
    close_conn(conn)
    if not user:
        # Return same error as wrong password to prevent user enumeration
        return error("Invalid credentials", 401)

    # Demo password check (replace with proper hash comparison in production)
    import hmac as _hmac
    if not _hmac.compare_digest(password, _DEMO_PASSWORD):
        return error("Invalid credentials", 401)

    token = create_token(user_id)
    return ok({"token": token, "expires_in": TOKEN_TTL}, 201)