"""Week 11: protected evidence storage helpers.

Evidence images live in one folder (EVIDENCE_DIR, default ./evidence). They are
NEVER exposed as static files; the only way to read one is the authenticated
GET /incidents/{id}/evidence endpoint. The database keeps only a relative path.
"""
import os
import tempfile
from pathlib import Path

from config import settings

MAX_EVIDENCE_BYTES = 5 * 1024 * 1024  # 5 MB per image

_SIGNATURES = (
    (b"\xff\xd8\xff", "jpeg", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "png", "image/png"),
)


def detect_image_type(head: bytes) -> tuple[str, str] | None:
    """Return (extension, media_type) from the file's magic bytes, else None.
    The file name or the client-sent content type are never trusted."""
    for prefix, ext, media in _SIGNATURES:
        if head.startswith(prefix):
            return ext, media
    return None


def evidence_root() -> Path:
    return Path(settings.evidence_dir).resolve()


def resolve_evidence_path(relative: str | None) -> Path | None:
    """Map a stored relative path to a real file path, or None if it would
    escape the evidence folder (.., absolute paths, symlinks)."""
    if not relative:
        return None
    root = evidence_root()
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def save_evidence(relative: str, data: bytes) -> Path:
    """Write atomically so a reader never sees a half-written image."""
    target = resolve_evidence_path(relative)
    if target is None:
        raise ValueError("unsafe evidence path")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return target
