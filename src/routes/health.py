"""Health check endpoint — verifies both read and write DB access."""

import time
from src.server import Router, Response
from src.database import get_conn, close_conn

router = Router()


@router.get("/health")
def health(req):
    db_read  = False
    db_write = False
    latency_ms = None

    conn = get_conn()
    try:
        t0 = time.monotonic()
        conn.execute("SELECT 1").fetchone()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
        latency_ms = round((time.monotonic() - t0) * 1000, 2)
        db_read  = True
        db_write = True
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
    finally:
        close_conn(conn)

    http_status = 200 if (db_read and db_write) else 503
    return Response(http_status, {
        "success": http_status == 200,
        "data": {
            "status": "ok" if http_status == 200 else "degraded",
            "database": {
                "read": db_read,
                "write": db_write,
                "latency_ms": latency_ms,
            },
            "service": "conversation-flow-backend",
            "version": "1.1.0",
        }
    })