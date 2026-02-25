"""
HTTP routes for the conversation flow endpoints.

Authentication: every route calls _require_auth(req) which validates the
Bearer token and returns the authenticated user_id. Routes that operate on
behalf of a user then assert the authenticated_id matches the requested user_id
to prevent IDOR (Insecure Direct Object Reference).

Input validation: all string inputs are length-checked before being passed
to the service layer.
"""

from src.server import Router, ok, error, Response
from src.routes.auth import require_auth, AuthError
from src.flow_service import (
    start_module,
    answer_question,
    resolve_deep_link,
    go_back,
)

router = Router()

# Field length limits
MAX_ID_LEN   = 128
MAX_TEXT_LEN = 1024


def _dispatch(result: dict) -> Response:
    """Convert flow_service result dict → HTTP Response."""
    status = result.get("status", 200)
    if "error" in result:
        body = {"success": False, "error": result["error"]}
        if "data" in result:
            body["data"] = result["data"]
        return Response(status, body)
    return Response(status, {"success": True, "data": result.get("data", {})})


def _validate_id(value: str, field: str):
    """Return an error Response if value is invalid, else None."""
    if not value:
        return error(f"'{field}' is required")
    if len(value) > MAX_ID_LEN:
        return error(f"'{field}' is too long (max {MAX_ID_LEN} characters)")
    return None


# ── POST /api/flow/start ──────────────────────────────────────────────────────

@router.post("/start")
def start(req):
    try:
        auth_user_id = require_auth(req)
    except AuthError as e:
        return error(str(e), 401)

    body = req.body or {}
    user_id   = (body.get("user_id") or "").strip()
    module_id = (body.get("module_id") or "").strip()

    err = _validate_id(user_id, "user_id") or _validate_id(module_id, "module_id")
    if err:
        return err

    # IDOR guard: authenticated user may only act as themselves
    if auth_user_id != user_id:
        return error("Forbidden: cannot start a module for another user.", 403)

    return _dispatch(start_module(user_id, module_id))


# ── POST /api/flow/answer ─────────────────────────────────────────────────────

@router.post("/answer")
def answer(req):
    try:
        auth_user_id = require_auth(req)
    except AuthError as e:
        return error(str(e), 401)

    body = req.body or {}
    user_id     = (body.get("user_id") or "").strip()
    module_id   = (body.get("module_id") or "").strip()
    question_id = (body.get("question_id") or "").strip()
    option_id   = (body.get("option_id") or "").strip()

    for field, val in [("user_id", user_id), ("module_id", module_id),
                       ("question_id", question_id), ("option_id", option_id)]:
        err = _validate_id(val, field)
        if err:
            return err

    if auth_user_id != user_id:
        return error("Forbidden: cannot answer on behalf of another user.", 403)

    return _dispatch(answer_question(user_id, module_id, question_id, option_id))


# ── GET /api/flow/resolve?user_id=&question_id= ───────────────────────────────

@router.get("/resolve")
def resolve(req):
    try:
        auth_user_id = require_auth(req)
    except AuthError as e:
        return error(str(e), 401)

    user_id     = req.query_params.get("user_id", "").strip()
    question_id = req.query_params.get("question_id", "").strip()

    err = _validate_id(user_id, "user_id") or _validate_id(question_id, "question_id")
    if err:
        return err

    if auth_user_id != user_id:
        return error("Forbidden: cannot resolve a deep link for another user.", 403)

    return _dispatch(resolve_deep_link(user_id, question_id))


# ── POST /api/flow/back ───────────────────────────────────────────────────────

@router.post("/back")
def back(req):
    try:
        auth_user_id = require_auth(req)
    except AuthError as e:
        return error(str(e), 401)

    body = req.body or {}
    user_id   = (body.get("user_id") or "").strip()
    module_id = (body.get("module_id") or "").strip()

    err = _validate_id(user_id, "user_id") or _validate_id(module_id, "module_id")
    if err:
        return err

    if auth_user_id != user_id:
        return error("Forbidden: cannot navigate back for another user.", 403)

    return _dispatch(go_back(user_id, module_id))