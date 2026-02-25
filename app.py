"""
Conversation Flow Backend Service — entry point.

Environment variables:
  DB_PATH         Path to SQLite DB file. Default: conversation_flow.db
  JWT_SECRET      Secret for signing JWT tokens. Default: change-me-in-production
  JWT_TTL_SECONDS Token lifetime in seconds. Default: 3600
  ALLOWED_ORIGINS Comma-separated CORS origins. Default: http://localhost:3000,...
  USER_PASSWORD   Demo shared password for token issuance. Default: demo-password
  LOG_LEVEL       Logging level (DEBUG/INFO/WARNING/ERROR). Default: INFO
"""

import sys
import logging
import os


def _setup_logging():
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        format="%(asctime)s %(levelname)-8s %(name)s  %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        level=getattr(logging, level, logging.INFO),
    )


def main():
    _setup_logging()
    logger = logging.getLogger(__name__)

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000

    logger.info("Initialising database...")
    from src.database import init_db
    init_db()

    logger.info("Seeding sample data...")
    from seed.seed_data import seed
    seed()

    from src.server import create_app
    app = create_app()
    logger.info("Server starting on http://0.0.0.0:%d", port)
    app.serve(port)


if __name__ == "__main__":
    main()