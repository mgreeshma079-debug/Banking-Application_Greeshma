"""Database helper - each service connects ONLY to its own database (DATABASE_URL)."""
from __future__ import annotations

import logging
import os
import time

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./local.db")

engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db(logger: logging.Logger, attempts: int = 30) -> None:
    """Create tables, retrying while the database container finishes starting."""
    for i in range(1, attempts + 1):
        try:
            Base.metadata.create_all(engine)
            logger.info("database ready")
            return
        except Exception as exc:  # pragma: no cover - startup race
            logger.warning("database not ready (attempt %s/%s): %s", i, attempts, exc.__class__.__name__)
            time.sleep(2)
    raise RuntimeError("database unavailable")


def db_healthy() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
