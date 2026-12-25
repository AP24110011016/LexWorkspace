"""Application settings, read from environment variables (see ../.env.example)."""
from __future__ import annotations

import base64
import os
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BACKEND_DIR.parent


def _load_dotenv() -> None:
    """Minimal .env loader (no extra dependency). Real env vars win."""
    for candidate in (PROJECT_DIR / ".env", BACKEND_DIR / ".env"):
        if candidate.exists():
            for line in candidate.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()


def _master_key() -> bytes:
    raw = os.environ.get("LEX_MASTER_KEY", "")
    if not raw:
        raise RuntimeError(
            "LEX_MASTER_KEY is not set. Run `python -m app.cli init-env` (creates .env with fresh keys)."
        )
    key = base64.b64decode(raw)
    if len(key) != 32:
        raise RuntimeError("LEX_MASTER_KEY must be 32 bytes, base64-encoded (AES-256).")
    return key


@dataclass(frozen=True)
class Settings:
    database_url: str = field(
        default_factory=lambda: os.environ.get(
            "LEX_DATABASE_URL", "postgresql+psycopg://lex:lex@localhost:5432/lexworkspace"
        )
    )
    jwt_secret: str = field(default_factory=lambda: os.environ.get("LEX_JWT_SECRET", ""))
    access_token_minutes: int = field(
        default_factory=lambda: int(os.environ.get("LEX_ACCESS_TOKEN_MINUTES", "480"))
    )
    storage_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("LEX_STORAGE_DIR", str(BACKEND_DIR / "storage")))
    )
    sample_data_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("LEX_SAMPLE_DATA_DIR", str(PROJECT_DIR / "sample_data")))
    )
    max_upload_bytes: int = field(
        default_factory=lambda: int(os.environ.get("LEX_MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
    )
    cors_origins: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            o.strip()
            for o in os.environ.get("LEX_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
            if o.strip()
        )
    )
    invitation_hours: int = field(default_factory=lambda: int(os.environ.get("LEX_INVITATION_HOURS", "72")))
    # Test-only crash injection point (e.g. "merge_before_commit"). Never set in normal use.
    crash_point: str = field(default_factory=lambda: os.environ.get("LEX_CRASH_POINT", ""))

    @property
    def master_key(self) -> bytes:
        return _master_key()


settings = Settings()
if not settings.jwt_secret:
    raise RuntimeError("LEX_JWT_SECRET is not set. Run `python -m app.cli init-env`.")
