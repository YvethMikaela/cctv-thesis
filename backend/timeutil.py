from datetime import datetime, timezone


def to_utc(dt: datetime | None = None) -> datetime:
    """Return an aware UTC datetime.

    - None -> now
    - naive (e.g. read back from SQLite, or sent without tzinfo) -> assumed UTC
    - aware -> converted to UTC
    """
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)
