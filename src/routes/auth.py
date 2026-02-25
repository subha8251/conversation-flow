"""
Authentication middleware.

Strategy: Bearer token in the Authorization header.
Tokens are HMAC-signed JWTs containing {"sub": user_id, "exp": unix_timestamp}.

For production, replace SECRET_KEY with a secure random value stored in an
environment variable (e.g. via AWS Secrets Manager or similar). Never hardcode it.

This module purposefully has zero external dependencies — JWT encode/decode is
implemented with stdlib hmac + hashlib so the project remains dependency-free.

Usage in routes:
    from src.routes.auth import require_auth, AuthError

    @router.post("/something")
    def my_route(req):
        try:
            user_id = require_auth(req)
        except AuthError as e:
            return error(str(e), 401)
        ...

Token issuance (POST /api/auth/token):
    Body: {"user_id": "...", "secret": "..."}
    Returns: {"token": "..."}
    (The "secret" here is a per-user password or a shared admin secret;
     in a real system this would be replaced by a proper identity provider.)
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import time

logger = logging.getLogger(__name__)

SECRET_KEY: str = os.environ.get("JWT_SECRET", "change-me-in-production-use-env-var")
TOKEN_TTL:  int = int(os.environ.get("JWT_TTL_SECONDS", str(3600)))  # 1 hour default


class AuthError(Exception):
    pass


# ── Minimal JWT (HS256) without third-party libs ─────────────────────────────

def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    # Re-add padding
    padding = 4 - len(s) % 4
    return base64.urlsafe_b64decode(s + "=" * padding)


def _sign(header_b64: str, payload_b64: str) -> str:
    message = f"{header_b64}.{payload_b64}".encode()
    sig = hmac.new(SECRET_KEY.encode(), message, hashlib.sha256).digest()
    return _b64url_encode(sig)


def create_token(user_id: str) -> str:
    """Create a signed JWT for the given user_id."""
    header  = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url_encode(json.dumps({
        "sub": user_id,
        "iat": int(time.time()),
        "exp": int(time.time()) + TOKEN_TTL,
    }).encode())
    signature = _sign(header, payload)
    return f"{header}.{payload}.{signature}"


def verify_token(token: str) -> str:
    """
    Verify a JWT and return the user_id (sub claim).
    Raises AuthError on any validation failure.
    """
    try:
        parts = token.split(".")
        if len(parts) != 3:
            raise AuthError("Invalid token format")

        header_b64, payload_b64, provided_sig = parts

        # Constant-time signature comparison to prevent timing attacks
        expected_sig = _sign(header_b64, payload_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            raise AuthError("Invalid token signature")

        payload = json.loads(_b64url_decode(payload_b64))

        if payload.get("exp", 0) < int(time.time()):
            raise AuthError("Token has expired")

        user_id = payload.get("sub")
        if not user_id:
            raise AuthError("Token missing subject claim")

        return user_id

    except AuthError:
        raise
    except Exception as exc:
        logger.debug("Token decode error: %s", exc)
        raise AuthError("Invalid token") from exc


def require_auth(req) -> str:
    """
    Extract and verify the Bearer token from the request.
    Returns the authenticated user_id.
    Raises AuthError if the token is missing or invalid.
    """
    auth_header = req.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise AuthError("Authorization header missing or not Bearer")
    token = auth_header[len("Bearer "):].strip()
    if not token:
        raise AuthError("Bearer token is empty")
    return verify_token(token)