"""Routes for managing Questions and their Options."""

from src.server import Router, ok, error
from src.database import get_conn, close_conn
import uuid

router = Router()

MAX_ID_LEN    = 128
MAX_TEXT_LEN  = 2048
MAX_ORDER_VAL = 9999


def _get_question_with_options(conn, qid: str):
    q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    if not q:
        return None
    opts = conn.execute(
        "SELECT * FROM options WHERE question_id=? ORDER BY display_order",
        (qid,)
    ).fetchall()
    return {**dict(q), "options": [dict(o) for o in opts]}


@router.get("/:question_id")
def get_question(req):
    qid = req.path_params["question_id"]
    if len(qid) > MAX_ID_LEN:
        return error("'question_id' is too long", 400)
    conn = get_conn()
    try:
        data = _get_question_with_options(conn, qid)
        if not data:
            return error("Question not found", 404)
        return ok(data)
    finally:
        close_conn(conn)


@router.post("/")
def create_question(req):
    body = req.body or {}
    module_id     = (body.get("module_id") or "").strip()
    text          = (body.get("text") or "").strip()
    is_checkpoint = bool(body.get("is_checkpoint", False))
    position      = body.get("position", 0)

    if not module_id:
        return error("'module_id' is required")
    if len(module_id) > MAX_ID_LEN:
        return error(f"'module_id' too long (max {MAX_ID_LEN} chars)")
    if not text:
        return error("'text' is required")
    if len(text) > MAX_TEXT_LEN:
        return error(f"'text' too long (max {MAX_TEXT_LEN} chars)")
    if not isinstance(position, int) or position < 0:
        return error("'position' must be a non-negative integer")

    conn = get_conn()
    try:
        if not conn.execute("SELECT id FROM modules WHERE id=?", (module_id,)).fetchone():
            return error("Module not found", 404)

        qid = str(uuid.uuid4())
        with conn:
            conn.execute(
                """INSERT INTO questions (id, module_id, text, is_checkpoint, position)
                   VALUES (?, ?, ?, ?, ?)""",
                (qid, module_id, text, 1 if is_checkpoint else 0, position)
            )
        return ok({"id": qid, "module_id": module_id, "text": text,
                   "is_checkpoint": is_checkpoint, "position": position,
                   "options": []}, 201)
    finally:
        close_conn(conn)


@router.post("/:question_id/options")
def add_option(req):
    body = req.body or {}
    qid              = req.path_params["question_id"]
    text             = (body.get("text") or "").strip()
    next_question_id = body.get("next_question_id")
    next_module_id   = body.get("next_module_id")
    display_order    = body.get("display_order", 0)

    if len(qid) > MAX_ID_LEN:
        return error("'question_id' is too long", 400)
    if not text:
        return error("'text' is required")
    if len(text) > MAX_TEXT_LEN:
        return error(f"'text' too long (max {MAX_TEXT_LEN} chars)")
    if next_question_id and len(next_question_id) > MAX_ID_LEN:
        return error("'next_question_id' too long")
    if next_module_id and len(next_module_id) > MAX_ID_LEN:
        return error("'next_module_id' too long")

    # Validate display_order is a sane integer
    try:
        display_order = int(display_order)
    except (TypeError, ValueError):
        return error("'display_order' must be an integer")
    if not (0 <= display_order <= MAX_ORDER_VAL):
        return error(f"'display_order' must be between 0 and {MAX_ORDER_VAL}")

    # Cannot set both (cross-module target is ambiguous)
    if next_module_id and next_question_id:
        return error("Provide either 'next_question_id' OR 'next_module_id', not both")

    # Strip empty strings to None so FK constraints work correctly
    next_question_id = next_question_id or None
    next_module_id   = next_module_id or None

    conn = get_conn()
    try:
        if not conn.execute("SELECT id FROM questions WHERE id=?", (qid,)).fetchone():
            return error("Question not found", 404)

        if next_question_id:
            if not conn.execute("SELECT id FROM questions WHERE id=?",
                                (next_question_id,)).fetchone():
                return error("'next_question_id' does not exist", 400)

        if next_module_id:
            if not conn.execute("SELECT id FROM modules WHERE id=?",
                                (next_module_id,)).fetchone():
                return error("'next_module_id' does not exist", 400)

        oid = str(uuid.uuid4())
        with conn:
            conn.execute(
                """INSERT INTO options
                   (id, question_id, text, next_question_id, next_module_id, display_order)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (oid, qid, text, next_question_id, next_module_id, display_order)
            )
        return ok({"id": oid, "question_id": qid, "text": text,
                   "next_question_id": next_question_id,
                   "next_module_id": next_module_id,
                   "display_order": display_order}, 201)
    finally:
        close_conn(conn)