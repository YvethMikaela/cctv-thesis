import os
import sqlite3

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import declarative_base, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./comproctor.db")

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
)


# Enforce foreign keys on every SQLite connection (including test engines)
@event.listens_for(Engine, "connect")
def enable_foreign_keys(dbapi_connection, connection_record):
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Columns added after the first release. create_all() makes new tables but
# never alters existing ones, so an old comproctor.db gets them added here.
_ADDED_COLUMNS = {
    "monitoring_sessions": {"started_by": "INTEGER REFERENCES users(id)"},
    "camera_status": {"last_heartbeat": "DATETIME", "last_frame_at": "DATETIME"},
    "tracks": {"last_seat_id": "TEXT"},
    "incidents": {
        "reviewed_by": "INTEGER REFERENCES users(id)",
        "evidence_uploaded": "BOOLEAN NOT NULL DEFAULT 0",
        "evidence_deleted_at": "DATETIME",
        "external_id": "TEXT",
        "seat_id": "TEXT",
        "review_note": "TEXT",
        "merged_into": "INTEGER REFERENCES incidents(id)",
    },
}

# SQLite cannot add a UNIQUE column with ALTER TABLE, so the uniqueness is a
# separate index.
_ADDED_INDEXES = {
    "incidents": [
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_incidents_external_id "
        "ON incidents (external_id)",
    ],
}


def upgrade_sqlite_schema(bind=None) -> None:
    bind = bind or engine
    if bind.dialect.name != "sqlite":
        return
    with bind.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            existing = {
                row[1]
                for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")
            }
            if not existing:
                continue  # table not created yet; create_all handles it
            for name, ddl in columns.items():
                if name not in existing:
                    conn.exec_driver_sql(
                        f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"
                    )
        for table, statements in _ADDED_INDEXES.items():
            if conn.exec_driver_sql(f"PRAGMA table_info({table})").first():
                for ddl in statements:
                    conn.exec_driver_sql(ddl)
