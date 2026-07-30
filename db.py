"""Подключение к базе. SQLite для прототипа — ноль настройки; переезд на
PostgreSQL меняет одну строку (переменная AGG_DB_URL)."""
import os
from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from models import Base

BASE_DIR = Path(__file__).resolve().parent
DB_URL = os.environ.get("AGG_DB_URL", f"sqlite:///{BASE_DIR / 'aggregator.db'}")

engine = create_engine(
    DB_URL,
    connect_args={"check_same_thread": False} if DB_URL.startswith("sqlite") else {},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(engine)
    if DB_URL.startswith("sqlite"):
        existing_tables = set(inspect(engine).get_table_names())
        columns = {
            table: {c["name"] for c in inspect(engine).get_columns(table)}
            for table in ("providers", "reviews", "ad_slots", "articles")
            if table in existing_tables
        }
        additions = {
            "providers": [
                ("uptime_sla_source_url", "VARCHAR(500) DEFAULT ''"),
                ("sla_checked_at", "DATE"),
            ],
            "reviews": [
                ("source", "VARCHAR(80) DEFAULT 'hostmetrics'"),
                ("source_url", "VARCHAR(500) DEFAULT ''"),
                ("external_id", "VARCHAR(160) DEFAULT ''"),
            ],
            "ad_slots": [
                ("creative_url", "VARCHAR(500) DEFAULT ''"),
                ("creative_type", "VARCHAR(30) DEFAULT 'html'"),
                ("internal_note", "TEXT DEFAULT ''"),
                ("alert_days", "INTEGER DEFAULT 7"),
                ("created_at", "DATETIME"),
                ("updated_at", "DATETIME"),
            ],
            "articles": [
                ("cover_url", "VARCHAR(500) DEFAULT ''"),
                ("seo_title", "VARCHAR(255) DEFAULT ''"),
                ("seo_description", "TEXT DEFAULT ''"),
                ("updated_at", "DATETIME"),
            ],
        }
        with engine.begin() as conn:
            for table, specs in additions.items():
                if table not in columns:
                    continue
                for name, sql_type in specs:
                    if name not in columns[table]:
                        conn.execute(text(
                            f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"
                        ))


def get_session():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()
