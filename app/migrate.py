"""Run Alembic migrations programmatically.

The app calls run_migrations() at startup, so a fresh container and an existing
database follow the same path: alembic_version says where the schema is, and
upgrade head brings it forward without dropping data.
"""
from pathlib import Path

from alembic import command
from alembic.config import Config

from .db import DATABASE_URL

ROOT = Path(__file__).resolve().parent.parent


def run_migrations(url: str | None = None) -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url or DATABASE_URL)
    command.upgrade(cfg, "head")
