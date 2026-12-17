"""Secrets and settings.

Order of precedence: environment variables, then app_secrets.json (created
automatically on first run with random values). Never hard-code secrets and
never commit app_secrets.json (it is in .gitignore).
"""
import json
import os
import secrets
from pathlib import Path

_SECRETS_FILE = Path(__file__).parent / "app_secrets.json"


def _file_secret(name: str) -> str:
    data = {}
    if _SECRETS_FILE.exists():
        data = json.loads(_SECRETS_FILE.read_text())
    if name not in data:
        data[name] = secrets.token_urlsafe(32)
        _SECRETS_FILE.write_text(json.dumps(data, indent=2))
        try:
            os.chmod(_SECRETS_FILE, 0o600)
        except OSError:
            pass  # not supported on some Windows setups
    return data[name]


def _get(env_name: str, file_name: str) -> str:
    return os.getenv(env_name) or _file_secret(file_name)


class Settings:
    @property
    def jwt_secret(self) -> str:
        return _get("JWT_SECRET", "jwt_secret")

    @property
    def pipeline_api_key(self) -> str:
        """Shared secret the AI pipeline sends in the X-API-Key header."""
        return _get("PIPELINE_API_KEY", "pipeline_api_key")

    @property
    def evidence_dir(self) -> str:
        """Protected folder for evidence images. Never served as static files."""
        return os.getenv("EVIDENCE_DIR") or str(Path(__file__).parent / "evidence")

    @property
    def access_token_minutes(self) -> int:
        return int(os.getenv("ACCESS_TOKEN_MINUTES", "480"))  # 8 hours


settings = Settings()
