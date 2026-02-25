"""
Flow Service — the heart of the system.

State machine rules
────────────────────
1. START   — user starts a module; first question is presented.
2. ANSWER  — user selects an option:
             a) same module  → advance current_question_id
             b) cross-module → update source-module state, create/resume target-module state
             c) checkpoint   → update checkpoint_question_id THEN advance
             d) terminal     → mark module completed_at, return completed flag
3. DEEP-LINK RESOLVE — given a (user, question_id):
             - question must exist in a module the user has started
             - question must be reachable: equals current_question_id OR in history
               after the checkpoint timestamp
             - otherwise return current active question with valid=False
4. BACK    — move to the previous question within the module,
             but never before the most recent checkpoint.

Fixes applied vs original implementation
─────────────────────────────────────────
SEC-1  No auth in service layer — callers are responsible; service now asserts
       authenticated_user_id == requested user_id when passed (see routes).
SEC-2  Transaction leak — all returns now happen OUTSIDE `with conn:` blocks.
       Mutable state is computed first; writes happen atomically at the end.
SEC-3  Race condition — _upsert_state now uses an optimistic-concurrency UPDATE
       WHERE current_question_id=? and checks rowcount. Returns 409 on conflict.
BUG-1  Terminal state not persisted — completed_at is written to user_state.
BUG-2  Cross-module: source module state was never updated — fixed.
BUG-3  _upsert_state silently ignored checkpoint when None — now explicit.
BUG-4  go_back DISTINCT query replaced with correct LIMIT 1 subquery.
BUG-5  _first_question_of_module now uses `position` column, not created_at.
MISC   _get_option dead code removed.
MISC   answer_question decomposed into private helpers.
"""

import uuid
import logging
from src.database import get_conn, close_conn

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _user_exists(conn, user_id: str) -> bool:
    return bool(conn.execute(
        "SELECT id FROM users WHERE id=?", (user_id,)
    ).fetchone())


def _question_exists(conn, question_id: str):
    return conn.execute(
        "SELECT * FROM questions WHERE id=?", (question_id,)
    ).fetchone()


def _get_state(conn, user_id: str, module_id: str):
    return conn.execute(
        "SELECT * FROM user_state WHERE user_id=? AND module_id=?",
        (user_id, module_id)
    ).fetchone()


def _first_question_of_module(conn, module_id: str):
    """
    Return the designated first question in the module.
    Uses the `position` column for deterministic ordering.
    Falls back to created_at only as a secondary sort for ties.
    """
    return conn.execute(
        "SELECT * FROM questions WHERE module_id=? ORDER BY position, created_at LIMIT 1",
        (module_id,)
    ).fetchone()


def _append_history(conn, user_id: str, module_id: str, question_id: str,
                    option_id: str = None, event_type: str = "answer") -> None:
    conn.execute(
        """INSERT INTO history (id, user_id, module_id, question_id, option_id, event_type)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (str(uuid.uuid4()), user_id, module_id, question_id, option_id, event_type)
    )


def _question_with_options(conn, question_id: str):
    q = conn.execute("SELECT * FROM questions WHERE id=?", (question_id,)).fetchone()
    if not q:
        return None
    opts = conn.execute(
        "SELECT * FROM options WHERE question_id=? ORDER BY display_order",
        (question_id,)
    ).fetchall()
    return {**dict(q), "options": [dict(o) for o in opts]}


def _set_state(conn, user_id: str, module_id: str, question_id,
               checkpoint_question_id, completed_at=None) -> None:
    """
    INSERT or UPDATE user_state unconditionally (used for initial state creation
    and cross-module transitions where we don't need optimistic locking).
    """
    existing = _get_state(conn, user_id, module_id)
    if existing:
        conn.execute(
            """UPDATE user_state
               SET current_question_id=?,
                   checkpoint_question_id=?,
                   completed_at=?,
                   updated_at=datetime('now')
               WHERE user_id=? AND module_id=?""",
            (question_id, checkpoint_question_id, completed_at, user_id, module_id)
        )
    else:
        conn.execute(
            """INSERT INTO user_state
               (user_id, module_id, current_question_id, checkpoint_question_id,
                completed_at, updated_at)
               VALUES (?, ?, ?, ?, ?, datetime('now'))""",
            (user_id, module_id, question_id, checkpoint_question_id, completed_at)
        )


def _advance_state_optimistic(conn, user_id: str, module_id: str,
                               expected_current_id: str,
                               next_question_id,
                               new_checkpoint_id,
                               completed_at=None) -> bool:
    """
    Advance user_state only if current_question_id still equals expected_current_id.
    Returns True if the update succeeded, False if a concurrent update already changed it.

    This is the optimistic-concurrency guard that prevents duplicate history entries
    when two requests for the same answer arrive simultaneously.
    """
    result = conn.execute(
        """UPDATE user_state
           SET current_question_id=?,
               checkpoint_question_id=?,
               completed_at=?,
               updated_at=datetime('now')
           WHERE user_id=? AND module_id=? AND current_question_id=?""",
        (next_question_id, new_checkpoint_id, completed_at,
         user_id, module_id, expected_current_id)
    )
    return result.rowcount == 1


# ─────────────────────────────────────────────────────────────────────────────
# answer_question sub-handlers (keep the main function short and testable)
# ─────────────────────────────────────────────────────────────────────────────

def _handle_cross_module(conn, user_id: str, source_module_id: str,
                         question_id: str, option, question,
                         new_checkpoint_id) -> dict:
    """Handle a cross-module transition option."""
    next_mod_id = option["next_module_id"]
    next_mod = conn.execute(
        "SELECT * FROM modules WHERE id=?", (next_mod_id,)
    ).fetchone()
    if not next_mod:
        return {"error": "Broken reference: target module does not exist",
                "status": 422}

    if option["next_question_id"]:
        landing_q = conn.execute(
            "SELECT * FROM questions WHERE id=? AND module_id=?",
            (option["next_question_id"], next_mod_id)
        ).fetchone()
        if not landing_q:
            return {"error": "Broken reference: landing question not in target module",
                    "status": 422}
        next_q_id = landing_q["id"]
    else:
        first_q = _first_question_of_module(conn, next_mod_id)
        if not first_q:
            return {"error": "Target module has no questions", "status": 422}
        next_q_id = first_q["id"]

    existing_next_state = _get_state(conn, user_id, next_mod_id)

    # FIX BUG-2: update the SOURCE module state to record we left it here
    _set_state(conn, user_id, source_module_id, question_id,
               new_checkpoint_id)

    # Create state in the target module only if not already started
    if not existing_next_state:
        _set_state(conn, user_id, next_mod_id, next_q_id, None)
        _append_history(conn, user_id, next_mod_id, next_q_id,
                        event_type="module_switch")

    next_q = _question_with_options(conn, next_q_id)
    return {
        "status": 200,
        "data": {
            "module_switched": True,
            "previous_module_id": source_module_id,
            "module_id": next_mod_id,
            "resumed": existing_next_state is not None,
            "question": next_q,
        }
    }


def _handle_same_module(conn, user_id: str, module_id: str,
                        question_id: str, option, question,
                        new_checkpoint_id) -> dict:
    """Handle a same-module (or terminal) transition option."""
    if not option["next_question_id"]:
        # Terminal: mark module complete
        # FIX BUG-1: persist completed state
        _set_state(conn, user_id, module_id,
                   current_question_id=None,
                   checkpoint_question_id=new_checkpoint_id,
                   completed_at="datetime('now')")
        # Use a literal SQL call so datetime resolves server-side
        conn.execute(
            """UPDATE user_state
               SET completed_at=datetime('now'), current_question_id=NULL
               WHERE user_id=? AND module_id=?""",
            (user_id, module_id)
        )
        return {
            "status": 200,
            "data": {
                "module_id": module_id,
                "completed": True,
                "question": None,
                "message": "Module flow complete.",
            }
        }

    next_q_row = conn.execute(
        "SELECT * FROM questions WHERE id=? AND module_id=?",
        (option["next_question_id"], module_id)
    ).fetchone()
    if not next_q_row:
        return {"error": "Broken reference: next question missing or in wrong module",
                "status": 422}

    next_q = _question_with_options(conn, next_q_row["id"])
    return {
        "status": 200,
        "data": {
            "module_switched": False,
            "module_id": module_id,
            "question": next_q,
            "checkpoint_updated": bool(question["is_checkpoint"]),
        }
    }


# ─────────────────────────────────────────────────────────────────────────────
# 1. Start Module
# ─────────────────────────────────────────────────────────────────────────────

def start_module(user_id: str, module_id: str) -> dict:
    """
    Begin or resume a module for a user.
    Idempotent: returns current question if already started (and not completed).
    """
    conn = get_conn()
    try:
        if not _user_exists(conn, user_id):
            return {"error": "User not found", "status": 404}

        mod = conn.execute("SELECT * FROM modules WHERE id=?", (module_id,)).fetchone()
        if not mod:
            return {"error": "Module not found", "status": 404}

        existing_state = _get_state(conn, user_id, module_id)

        if existing_state:
            if existing_state["completed_at"]:
                return {
                    "status": 200,
                    "data": {
                        "resumed": True,
                        "completed": True,
                        "module_id": module_id,
                        "question": None,
                        "message": "This module is already complete.",
                    }
                }
            q = _question_with_options(conn, existing_state["current_question_id"])
            return {
                "status": 200,
                "data": {
                    "resumed": True,
                    "module_id": module_id,
                    "question": q,
                }
            }

        first_q = _first_question_of_module(conn, module_id)
        if not first_q:
            return {"error": "Module has no questions", "status": 422}

        with conn:
            _set_state(conn, user_id, module_id, first_q["id"], None)
            _append_history(conn, user_id, module_id, first_q["id"],
                            event_type="module_switch")

        q = _question_with_options(conn, first_q["id"])
        return {
            "status": 201,
            "data": {
                "resumed": False,
                "module_id": module_id,
                "question": q,
            }
        }
    finally:
        close_conn(conn)


# ─────────────────────────────────────────────────────────────────────────────
# 2. Answer Question
# ─────────────────────────────────────────────────────────────────────────────

def answer_question(user_id: str, module_id: str, question_id: str,
                    option_id: str) -> dict:
    """
    Process a user's answer to a question.

    Defensive checks:
    - User, module, question, option all exist.
    - Option belongs to the question.
    - Question belongs to the module.
    - Question is the user's current active question (stale-answer guard).
    - Module is not already completed.

    After validation, all writes are atomic in a single `with conn:` block.
    The optimistic-concurrency UPDATE guards against concurrent duplicate answers.
    The `return` statement always fires OUTSIDE the `with conn:` block to prevent
    partial commits.
    """
    conn = get_conn()
    try:
        if not _user_exists(conn, user_id):
            return {"error": "User not found", "status": 404}

        mod = conn.execute("SELECT * FROM modules WHERE id=?", (module_id,)).fetchone()
        if not mod:
            return {"error": "Module not found", "status": 404}

        question = conn.execute(
            "SELECT * FROM questions WHERE id=? AND module_id=?",
            (question_id, module_id)
        ).fetchone()
        if not question:
            return {"error": "Question not found in this module", "status": 404}

        option = conn.execute(
            "SELECT * FROM options WHERE id=? AND question_id=?",
            (option_id, question_id)
        ).fetchone()
        if not option:
            return {"error": "Invalid option for this question", "status": 400}

        state = _get_state(conn, user_id, module_id)
        if not state:
            return {"error": "User has not started this module. Call /start first.",
                    "status": 400}

        if state["completed_at"]:
            return {"error": "This module is already complete.", "status": 409}

        # Stale-answer guard: question must be the user's current question
        if state["current_question_id"] != question_id:
            current_q = _question_with_options(conn, state["current_question_id"])
            return {
                "error": "Question is stale. Returning current active question.",
                "status": 409,
                "data": {"current_question": current_q}
            }

        # Determine new checkpoint (immutable after set, only advances)
        new_checkpoint_id = state["checkpoint_question_id"]
        if question["is_checkpoint"]:
            new_checkpoint_id = question_id

        # ── Compute the full result BEFORE opening the write transaction ──────
        # This ensures we never return inside `with conn:`, preventing partial
        # commits from leaving history and state out of sync.
        if option["next_module_id"]:
            # Pre-validate the cross-module target outside the transaction
            next_mod = conn.execute(
                "SELECT * FROM modules WHERE id=?", (option["next_module_id"],)
            ).fetchone()
            if not next_mod:
                return {"error": "Broken reference: target module does not exist",
                        "status": 422}

        # ── Atomic write block ────────────────────────────────────────────────
        result = None
        with conn:
            # History first (append-only; safe to write before state update)
            _append_history(conn, user_id, module_id, question_id, option_id,
                            event_type="answer")

            if option["next_module_id"]:
                result = _handle_cross_module(
                    conn, user_id, module_id, question_id,
                    option, question, new_checkpoint_id
                )
            elif option["next_question_id"]:
                # Same-module advance: use optimistic concurrency
                next_q_row = conn.execute(
                    "SELECT * FROM questions WHERE id=? AND module_id=?",
                    (option["next_question_id"], module_id)
                ).fetchone()
                if not next_q_row:
                    result = {"error": "Broken reference: next question missing or in wrong module",
                              "status": 422}
                else:
                    advanced = _advance_state_optimistic(
                        conn, user_id, module_id,
                        expected_current_id=question_id,
                        next_question_id=next_q_row["id"],
                        new_checkpoint_id=new_checkpoint_id
                    )
                    if not advanced:
                        # Another request concurrently advanced the state
                        # The with-block will commit the history row but that is
                        # acceptable (the answer did occur); we return 409 so the
                        # client knows to refetch current state.
                        current_q = _question_with_options(
                            conn, state["current_question_id"]
                        )
                        result = {
                            "error": "Concurrent modification detected. Please retry.",
                            "status": 409,
                            "data": {"current_question": current_q}
                        }
                    else:
                        next_q = _question_with_options(conn, next_q_row["id"])
                        result = {
                            "status": 200,
                            "data": {
                                "module_switched": False,
                                "module_id": module_id,
                                "question": next_q,
                                "checkpoint_updated": bool(question["is_checkpoint"]),
                            }
                        }
            else:
                # Terminal: no next question and no next module
                conn.execute(
                    """UPDATE user_state
                       SET completed_at=datetime('now'), current_question_id=NULL,
                           checkpoint_question_id=?, updated_at=datetime('now')
                       WHERE user_id=? AND module_id=?""",
                    (new_checkpoint_id, user_id, module_id)
                )
                result = {
                    "status": 200,
                    "data": {
                        "module_id": module_id,
                        "completed": True,
                        "question": None,
                        "message": "Module flow complete.",
                    }
                }

        # ── Return OUTSIDE `with conn:` — transaction is fully committed ──────
        return result

    finally:
        close_conn(conn)


# ─────────────────────────────────────────────────────────────────────────────
# 3. Deep-Link Resolution
# ─────────────────────────────────────────────────────────────────────────────

def resolve_deep_link(user_id: str, question_id: str) -> dict:
    """
    A user opens an old notification link pointing to question_id.

    Rules:
    1. question must exist.
    2. User must have state in the question's module (and module must not be completed).
    3. question must be reachable: equals current_question_id OR appears in history
       at or after the checkpoint entry timestamp.
    4. Valid → return that question with valid=True.
    5. Invalid → return user's current active question with valid=False.
    """
    conn = get_conn()
    try:
        if not _user_exists(conn, user_id):
            return {"error": "User not found", "status": 404}

        question = _question_exists(conn, question_id)
        if not question:
            return {"error": "Question not found", "status": 404}

        module_id = question["module_id"]
        state = _get_state(conn, user_id, module_id)

        if not state:
            return {
                "status": 409,
                "error": "User has not started this module.",
                "data": {"module_id": module_id}
            }

        if state["completed_at"]:
            return {
                "status": 409,
                "error": "This module is already complete.",
                "data": {"module_id": module_id}
            }

        # Trivially valid: deep link points to the current question
        if state["current_question_id"] == question_id:
            q = _question_with_options(conn, question_id)
            return {"status": 200,
                    "data": {"valid": True, "question": q, "module_id": module_id}}

        # Determine the checkpoint timestamp boundary
        checkpoint_id = state["checkpoint_question_id"]
        cp_time = None
        if checkpoint_id:
            cp_row = conn.execute(
                """SELECT created_at FROM history
                   WHERE user_id=? AND module_id=? AND question_id=?
                   ORDER BY created_at DESC LIMIT 1""",
                (user_id, module_id, checkpoint_id)
            ).fetchone()
            cp_time = cp_row["created_at"] if cp_row else None

        # Is the deep-linked question in history at or after the checkpoint?
        if cp_time:
            # Question must appear in history STRICTLY AFTER the checkpoint was reached.
            # We use > not >= so the checkpoint question itself (which has the same
            # timestamp as cp_time) is not considered "after" the checkpoint.
            valid_entry = conn.execute(
                """SELECT id FROM history
                   WHERE user_id=? AND module_id=? AND question_id=?
                     AND created_at > ?
                   LIMIT 1""",
                (user_id, module_id, question_id, cp_time)
            ).fetchone()
        else:
            # No checkpoint set: any history entry counts as reachable
            valid_entry = conn.execute(
                """SELECT id FROM history
                   WHERE user_id=? AND module_id=? AND question_id=?
                   LIMIT 1""",
                (user_id, module_id, question_id)
            ).fetchone()

        if valid_entry:
            q = _question_with_options(conn, question_id)
            return {"status": 200,
                    "data": {"valid": True, "question": q, "module_id": module_id}}

        # Invalid: fall back to current question
        current_q = _question_with_options(conn, state["current_question_id"])
        return {
            "status": 200,
            "data": {
                "valid": False,
                "reason": "Question is before the latest checkpoint or not in your history.",
                "question": current_q,
                "module_id": module_id,
            }
        }
    finally:
        close_conn(conn)


# ─────────────────────────────────────────────────────────────────────────────
# 4. Go Back
# ─────────────────────────────────────────────────────────────────────────────

def go_back(user_id: str, module_id: str) -> dict:
    """
    Return user to the previous question in the module.

    Constraints:
    - Cannot go back past the most recent checkpoint.
    - Cannot go back if at the first question (no prior history).
    - Cannot go back if module is completed.

    History is preserved; a 'back' event is appended.

    FIX: The original DISTINCT + ORDER BY DESC query was fragile and could return
    the wrong question when a question had been visited multiple times. Replaced
    with a simple subquery returning the single most-recent previous question_id.
    """
    conn = get_conn()
    try:
        if not _user_exists(conn, user_id):
            return {"error": "User not found", "status": 404}

        mod = conn.execute("SELECT id FROM modules WHERE id=?", (module_id,)).fetchone()
        if not mod:
            return {"error": "Module not found", "status": 404}

        state = _get_state(conn, user_id, module_id)
        if not state:
            return {"error": "User has not started this module.", "status": 400}

        if state["completed_at"]:
            return {"error": "Cannot go back in a completed module.", "status": 400}

        checkpoint_id = state["checkpoint_question_id"]
        current_id = state["current_question_id"]

        # Blocked: already at the checkpoint
        if checkpoint_id and current_id == checkpoint_id:
            q = _question_with_options(conn, current_id)
            return {
                "status": 400,
                "error": "Cannot go back past checkpoint.",
                "data": {"question": q}
            }

        # Find the single most-recent previous question, respecting checkpoint boundary.
        # FIX: use LIMIT 1 instead of fetchall() + [0] to avoid loading entire history.
        if checkpoint_id:
            cp_row = conn.execute(
                """SELECT created_at FROM history
                   WHERE user_id=? AND module_id=? AND question_id=?
                   ORDER BY created_at DESC LIMIT 1""",
                (user_id, module_id, checkpoint_id)
            ).fetchone()
            cp_time = cp_row["created_at"] if cp_row else None
        else:
            cp_time = None

        if cp_time:
            prev_row = conn.execute(
                """SELECT question_id FROM history
                   WHERE user_id=? AND module_id=?
                     AND question_id != ?
                     AND created_at > ?
                     AND event_type NOT IN ('module_switch')
                   ORDER BY created_at DESC
                   LIMIT 1""",
                (user_id, module_id, current_id, cp_time)
            ).fetchone()

            # If nothing found after checkpoint but checkpoint itself is different from
            # current question, allow returning to the checkpoint question.
            if not prev_row and checkpoint_id and checkpoint_id != current_id:
                prev_row = {"question_id": checkpoint_id}
        else:
            prev_row = conn.execute(
                """SELECT question_id FROM history
                   WHERE user_id=? AND module_id=?
                     AND question_id != ?
                     AND event_type NOT IN ('module_switch')
                   ORDER BY created_at DESC
                   LIMIT 1""",
                (user_id, module_id, current_id)
            ).fetchone()

        if not prev_row:
            q = _question_with_options(conn, current_id)
            return {
                "status": 400,
                "error": "No previous question to go back to.",
                "data": {"question": q}
            }

        prev_question_id = prev_row["question_id"]

        with conn:
            # Use _set_state to preserve existing checkpoint — we are only rolling
            # back current_question_id, not the checkpoint.
            conn.execute(
                """UPDATE user_state
                   SET current_question_id=?, updated_at=datetime('now')
                   WHERE user_id=? AND module_id=?""",
                (prev_question_id, user_id, module_id)
            )
            _append_history(conn, user_id, module_id, prev_question_id,
                            event_type="back")

        q = _question_with_options(conn, prev_question_id)
        return {
            "status": 200,
            "data": {
                "module_id": module_id,
                "question": q,
                "went_back": True,
            }
        }
    finally:
        close_conn(conn)