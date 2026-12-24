from sqlalchemy import create_engine, inspect

from database import Base, upgrade_sqlite_schema


def test_old_database_gets_new_columns(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:  # tables as they were before auth/evidence
        conn.exec_driver_sql(
            "CREATE TABLE monitoring_sessions (id INTEGER PRIMARY KEY, "
            "session_name TEXT NOT NULL, status TEXT NOT NULL, "
            "started_at DATETIME, ended_at DATETIME)")
        conn.exec_driver_sql(
            "CREATE TABLE incidents (id INTEGER PRIMARY KEY, session_id INTEGER, "
            "camera_id INTEGER, track_id INTEGER, behavior_type TEXT NOT NULL, "
            "start_ts DATETIME NOT NULL, end_ts DATETIME, review_status TEXT NOT NULL, "
            "reviewed_at DATETIME, evidence_path TEXT)")
        conn.exec_driver_sql(
            "CREATE TABLE camera_status (id INTEGER PRIMARY KEY, "
            "camera_name TEXT NOT NULL UNIQUE, status TEXT NOT NULL, "
            "last_seen DATETIME)")
        conn.exec_driver_sql(
            "INSERT INTO incidents (session_id, camera_id, behavior_type, start_ts, "
            "review_status) VALUES (1, 1, 'repeated_head_turning', '2026-01-01', 'Pending')")

    Base.metadata.create_all(bind=engine)
    upgrade_sqlite_schema(engine)
    upgrade_sqlite_schema(engine)  # running twice is harmless

    cols = {c["name"] for c in inspect(engine).get_columns("incidents")}
    assert {"reviewed_by", "evidence_uploaded", "evidence_deleted_at",
            "external_id", "seat_id", "review_note", "merged_into"} <= cols
    indexes = {i["name"] for i in inspect(engine).get_indexes("incidents")}
    assert "ix_incidents_external_id" in indexes
    cols = {c["name"] for c in inspect(engine).get_columns("monitoring_sessions")}
    assert "started_by" in cols
    assert "users" in inspect(engine).get_table_names()
    cols = {c["name"] for c in inspect(engine).get_columns("camera_status")}
    assert {"last_heartbeat", "last_frame_at"} <= cols
    with engine.connect() as conn:
        assert conn.exec_driver_sql(
            "SELECT evidence_uploaded FROM incidents").scalar() == 0
