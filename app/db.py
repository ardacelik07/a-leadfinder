"""Database engine + session management."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models import Base

_connect_args = (
    {"check_same_thread": False}
    if settings.database_url.startswith("sqlite")
    else {}
)

engine = create_engine(settings.database_url, connect_args=_connect_args, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def _migrate_sqlite_columns() -> None:
    """Add new Campaign columns on existing SQLite DBs (create_all won't alter)."""
    if not settings.database_url.startswith("sqlite"):
        return
    insp = inspect(engine)
    if "campaigns" not in insp.get_table_names():
        return
    existing = {c["name"] for c in insp.get_columns("campaigns")}
    additions = {
        "sender_company": "VARCHAR(255) DEFAULT ''",
        "sender_website": "VARCHAR(512) DEFAULT ''",
        "sender_name": "VARCHAR(255) DEFAULT ''",
        "sender_email": "VARCHAR(320) DEFAULT ''",
        "product_pitch": "TEXT DEFAULT ''",
        "sender_phone": "VARCHAR(64) DEFAULT ''",
        "reference_clients": "TEXT DEFAULT ''",
        "smartlead_campaign_id": "VARCHAR(64) DEFAULT ''",
    }
    with engine.begin() as conn:
        for col, typedef in additions.items():
            if col not in existing:
                conn.execute(text(f"ALTER TABLE campaigns ADD COLUMN {col} {typedef}"))

    if "leads" in insp.get_table_names():
        lead_cols = {c["name"] for c in insp.get_columns("leads")}
        lead_additions = {
            "first_name": "VARCHAR(128) DEFAULT ''",
            "last_name": "VARCHAR(128) DEFAULT ''",
            "emails": "TEXT DEFAULT ''",
            "run_id": "INTEGER",
        }
        with engine.begin() as conn:
            for col, typedef in lead_additions.items():
                if col not in lead_cols:
                    conn.execute(text(f"ALTER TABLE leads ADD COLUMN {col} {typedef}"))


def init_db() -> None:
    """Create all tables. Safe to call repeatedly."""
    Base.metadata.create_all(bind=engine)
    _migrate_sqlite_columns()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional session scope."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
