"""
Database layer — SQLite with WAL mode, foreign keys enforced, proper indexes.

Design notes
────────────
- _configure_conn() centralises ALL pragma setup so no connection ever runs
  without FK enforcement or WAL mode, regardless of how it was opened.
- In-memory shared connection for tests is isolated behind a flag, not
  baked into the production get_conn() logic.
- CHECK constraint on history.event_type prevents silent typo bugs.
- Additional composite indexes cover the hot query paths.
"""

import sqlite3
import os
import threading
import logging

logger = logging.getLogger(__name__)

DB_PATH = os.environ.get("DB_PATH", "conversation_flow.db")

# Shared connection for :memory: test mode only.
_shared_conn = None
# Serialise writes through the shared connection in threaded test mode.
_shared_conn_lock = threading.Lock()


def _configure_conn(conn: sqlite3.Connection) -> sqlite3.Connection:
    """Apply all PRAGMAs and row_factory to a fresh connection."""
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")  # safe with WAL, faster than FULL
    conn.execute("PRAGMA busy_timeout=5000")   # wait up to 5s on write lock
    # Verify FK enforcement actually took effect
    fk_on = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    if not fk_on:
        logger.warning("PRAGMA foreign_keys could not be enabled on this connection")
    return conn


def get_conn() -> sqlite3.Connection:
    """
    Return a configured SQLite connection.

    For :memory: databases (test mode), returns the module-level shared
    connection so all callers within the same test process share state.
    The shared connection is protected by _shared_conn_lock for thread safety.
    For file-based databases (production), returns a new connection each time.
    """
    global _shared_conn
    if DB_PATH == ":memory:":
        with _shared_conn_lock:
            if _shared_conn is None:
                _shared_conn = _configure_conn(
                    sqlite3.connect(":memory:", check_same_thread=False)
                )
        return _shared_mem_conn_proxy()
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    return _configure_conn(conn)


class _SharedConnProxy:
    """
    Thin proxy around the shared in-memory connection that serialises
    all operations using the module-level lock. This prevents SQLite
    'bad parameter or other API misuse' errors when multiple threads
    share a single connection object.
    """
    def __init__(self, real_conn, lock):
        self._conn = real_conn
        self._lock = lock

    def __getattr__(self, name):
        attr = getattr(self._conn, name)
        if callable(attr):
            def locked(*args, **kwargs):
                with self._lock:
                    return attr(*args, **kwargs)
            return locked
        return attr

    def __enter__(self):
        return self._conn.__enter__()

    def __exit__(self, *args):
        with self._lock:
            return self._conn.__exit__(*args)


def _shared_mem_conn_proxy():
    return _SharedConnProxy(_shared_conn, _shared_conn_lock)


def close_conn(conn) -> None:
    """Close connection only if it is not the shared in-memory test connection."""
    global _shared_conn
    # If it's the proxy wrapping the shared conn, don't close
    if isinstance(conn, _SharedConnProxy):
        return
    if conn is not _shared_conn:
        conn.close()


def init_db() -> None:
    """
    Create all tables and indexes. Safe to call multiple times (IF NOT EXISTS).

    Schema rationale
    ────────────────
    modules      — top-level grouping of questions
    questions    — immutable flow nodes; is_checkpoint flags context-reset points;
                   position column gives deterministic ordering within a module
    options      — directed edges in the flow graph; next_* are nullable for terminals;
                   only one of next_question_id / next_module_id may be non-NULL
    users        — simple user registry
    user_state   — ONE row per (user, module); tracks current position + last checkpoint;
                   completed_at marks terminal completion to distinguish active vs done
    history      — append-only event log; never mutated after INSERT

    Indexes cover:
      - history lookups by (user, module, question) for deep-link and go_back
      - history lookups by (user, module) ordered by time for history endpoint
      - questions by (module, position) for first-question resolution
    """
    conn = get_conn()
    # Use individual execute() calls, NOT executescript(), because executescript
    # issues an implicit COMMIT that bypasses foreign_key enforcement.
    statements = [
        """CREATE TABLE IF NOT EXISTS modules (
            id          TEXT PRIMARY KEY,
            name        TEXT NOT NULL,
            description TEXT,
            created_at  TEXT NOT NULL DEFAULT (datetime('now'))
        )""",

        """CREATE TABLE IF NOT EXISTS questions (
            id              TEXT PRIMARY KEY,
            module_id       TEXT NOT NULL REFERENCES modules(id) ON DELETE RESTRICT,
            text            TEXT NOT NULL,
            is_checkpoint   INTEGER NOT NULL DEFAULT 0 CHECK(is_checkpoint IN (0, 1)),
            position        INTEGER NOT NULL DEFAULT 0,
            created_at      TEXT NOT NULL DEFAULT (datetime('now'))
        )""",

        """CREATE TABLE IF NOT EXISTS options (
            id                  TEXT PRIMARY KEY,
            question_id         TEXT NOT NULL REFERENCES questions(id) ON DELETE RESTRICT,
            text                TEXT NOT NULL,
            next_question_id    TEXT REFERENCES questions(id) ON DELETE SET NULL,
            next_module_id      TEXT REFERENCES modules(id)   ON DELETE SET NULL,
            display_order       INTEGER NOT NULL DEFAULT 0,
            created_at          TEXT NOT NULL DEFAULT (datetime('now')),
            CHECK(
                NOT (next_question_id IS NOT NULL AND next_module_id IS NOT NULL)
            )
        )""",

        """CREATE TABLE IF NOT EXISTS users (
            id          TEXT PRIMARY KEY,
            name        TEXT NOT NULL,
            created_at  TEXT NOT NULL DEFAULT (datetime('now'))
        )""",

        """CREATE TABLE IF NOT EXISTS user_state (
            user_id                 TEXT NOT NULL REFERENCES users(id)     ON DELETE CASCADE,
            module_id               TEXT NOT NULL REFERENCES modules(id)   ON DELETE RESTRICT,
            current_question_id     TEXT          REFERENCES questions(id) ON DELETE SET NULL,
            checkpoint_question_id  TEXT          REFERENCES questions(id) ON DELETE SET NULL,
            completed_at            TEXT,
            updated_at              TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (user_id, module_id)
        )""",

        """CREATE TABLE IF NOT EXISTS history (
            id          TEXT PRIMARY KEY,
            user_id     TEXT NOT NULL REFERENCES users(id)     ON DELETE CASCADE,
            module_id   TEXT NOT NULL REFERENCES modules(id)   ON DELETE RESTRICT,
            question_id TEXT NOT NULL REFERENCES questions(id) ON DELETE RESTRICT,
            option_id   TEXT          REFERENCES options(id)   ON DELETE SET NULL,
            event_type  TEXT NOT NULL DEFAULT 'answer'
                            CHECK(event_type IN ('answer', 'module_switch', 'back')),
            created_at  TEXT NOT NULL DEFAULT (datetime('now'))
        )""",

        # Composite index covering the hot go_back / deep-link query patterns
        """CREATE INDEX IF NOT EXISTS idx_history_user_module_question
            ON history(user_id, module_id, question_id, created_at)""",

        # Index for fetching a user's full history ordered by time
        """CREATE INDEX IF NOT EXISTS idx_history_user_module_time
            ON history(user_id, module_id, created_at)""",

        # Index for state lookups by user
        """CREATE INDEX IF NOT EXISTS idx_state_user
            ON user_state(user_id)""",

        # Index for first-question resolution
        """CREATE INDEX IF NOT EXISTS idx_questions_module_position
            ON questions(module_id, position)""",
    ]
    with conn:
        for stmt in statements:
            conn.execute(stmt)


def reset_db() -> None:
    """Drop and recreate all tables. Tests only."""
    global _shared_conn
    _shared_conn = None
    conn = get_conn()
    with conn:
        for tbl in ("history", "user_state", "options", "questions", "modules", "users"):
            conn.execute(f"DROP TABLE IF EXISTS {tbl}")
    init_db()