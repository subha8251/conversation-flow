"""Routes for user management."""

from src.server import Router, ok, error
from src.routes.auth import require_auth, AuthError
from src.database import get_conn, close_conn
import uuid

router = Router()

MAX_NAME_LEN = 255
MAX_ID_LEN   = 128


@router.post("/")
def create_user(req):
    # User creation is open (registration endpoint).
    # In production, restrict this or require an admin token.
    body = req.body or {}
    name = (body.get("name") or "").strip()
    if not name:
        return error("'name' is required")
    if len(name) > MAX_NAME_LEN:
        return error(f"'name' must be under {MAX_NAME_LEN} characters")

    uid = str(uuid.uuid4())
    conn = get_conn()
    try:
        with conn:
            conn.execute("INSERT INTO users (id, name) VALUES (?, ?)", (uid, name))
        return ok({"id": uid, "name": name}, 201)
    finally:
        close_conn(conn)


@router.get("/:user_id")
def get_user(req):
    try:
        auth_user_id = require_auth(req)
    except AuthError as e:
        return error(str(e), 401)

    uid = req.path_params["user_id"]
    if len(uid) > MAX_ID_LEN:
        return error("'user_id' is too long", 400)

    # Users can only view their own profile (unless you add an admin role)
    if auth_user_id != uid:
        return error("Forbidden", 403)

    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            return error("User not found", 404)
        return ok(dict(row))
    finally:
        close_conn(conn)


@router.get("/:user_id/history")
def get_user_history(req):
    try:
        auth_user_id = require_auth(req)
    except AuthError as e:
        return error(str(e), 401)

    uid = req.path_params["user_id"]
    if len(uid) > MAX_ID_LEN:
        return error("'user_id' is too long", 400)

    # IDOR fix: users can only view their own history
    if auth_user_id != uid:
        return error("Forbidden", 403)

    conn = get_conn()
    try:
        if not conn.execute("SELECT id FROM users WHERE id=?", (uid,)).fetchone():
            return error("User not found", 404)

        rows = conn.execute("""
            SELECT h.id, h.user_id, h.module_id, h.question_id, h.option_id,
                   h.event_type, h.created_at,
                   q.text  AS question_text,
                   o.text  AS option_text,
                   m.name  AS module_name
            FROM history h
            JOIN questions q ON q.id = h.question_id
            LEFT JOIN options o ON o.id = h.option_id
            JOIN modules m ON m.id = h.module_id
            WHERE h.user_id=?
            ORDER BY h.created_at
        """, (uid,)).fetchall()
        return ok([dict(r) for r in rows])
    finally:
        close_conn(conn)


@router.get("/:user_id/state")
def get_user_state(req):
    try:
        auth_user_id = require_auth(req)
    except AuthError as e:
        return error(str(e), 401)

    uid = req.path_params["user_id"]
    if len(uid) > MAX_ID_LEN:
        return error("'user_id' is too long", 400)

    # IDOR fix: users can only view their own state
    if auth_user_id != uid:
        return error("Forbidden", 403)

    conn = get_conn()
    try:
        if not conn.execute("SELECT id FROM users WHERE id=?", (uid,)).fetchone():
            return error("User not found", 404)

        rows = conn.execute("""
            SELECT us.*, m.name AS module_name,
                   q.text AS current_question_text
            FROM user_state us
            JOIN modules m ON m.id = us.module_id
            LEFT JOIN questions q ON q.id = us.current_question_id
            WHERE us.user_id=?
        """, (uid,)).fetchall()
        return ok([dict(r) for r in rows])
    finally:
        close_conn(conn)