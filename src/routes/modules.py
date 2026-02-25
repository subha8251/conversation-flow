"""Routes for managing Modules."""

from src.server import Router, ok, error
from src.database import get_conn, close_conn
import uuid

router = Router()

MAX_ID_LEN   = 128
MAX_NAME_LEN = 255
MAX_DESC_LEN = 1024


@router.get("/")
def list_modules(req):
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM modules ORDER BY created_at").fetchall()
        return ok([dict(r) for r in rows])
    finally:
        close_conn(conn)


@router.post("/")
def create_module(req):
    body = req.body or {}
    name = (body.get("name") or "").strip()
    desc = (body.get("description") or "").strip()

    if not name:
        return error("'name' is required")
    if len(name) > MAX_NAME_LEN:
        return error(f"'name' too long (max {MAX_NAME_LEN} chars)")
    if desc and len(desc) > MAX_DESC_LEN:
        return error(f"'description' too long (max {MAX_DESC_LEN} chars)")

    mid = str(uuid.uuid4())
    conn = get_conn()
    try:
        with conn:
            conn.execute(
                "INSERT INTO modules (id, name, description) VALUES (?, ?, ?)",
                (mid, name, desc or None)
            )
        return ok({"id": mid, "name": name, "description": desc or None}, 201)
    finally:
        close_conn(conn)


@router.get("/:module_id")
def get_module(req):
    mid = req.path_params["module_id"]
    if len(mid) > MAX_ID_LEN:
        return error("'module_id' is too long", 400)
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM modules WHERE id=?", (mid,)).fetchone()
        if not row:
            return error("Module not found", 404)
        return ok(dict(row))
    finally:
        close_conn(conn)


@router.get("/:module_id/questions")
def get_module_questions(req):
    mid = req.path_params["module_id"]
    if len(mid) > MAX_ID_LEN:
        return error("'module_id' is too long", 400)
    conn = get_conn()
    try:
        if not conn.execute("SELECT id FROM modules WHERE id=?", (mid,)).fetchone():
            return error("Module not found", 404)

        questions = conn.execute(
            "SELECT * FROM questions WHERE module_id=? ORDER BY position, created_at",
            (mid,)
        ).fetchall()

        result = []
        for q in questions:
            opts = conn.execute(
                "SELECT * FROM options WHERE question_id=? ORDER BY display_order",
                (q["id"],)
            ).fetchall()
            result.append({**dict(q), "options": [dict(o) for o in opts]})
        return ok(result)
    finally:
        close_conn(conn)