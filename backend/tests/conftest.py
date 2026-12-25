"""Test setup: a separate PostgreSQL database (LEX_TEST_DATABASE_URL) is reset and re-seeded with
the assignment's starting state before every test."""
from __future__ import annotations

import base64
import os
import tempfile

os.environ["LEX_DATABASE_URL"] = os.environ.get(
    "LEX_TEST_DATABASE_URL", "postgresql+psycopg://lex:lex@localhost:5432/lexworkspace_test")
os.environ.setdefault("LEX_JWT_SECRET", "test-secret-" + "x" * 40)
os.environ.setdefault("LEX_MASTER_KEY", base64.b64encode(b"k" * 32).decode())
os.environ["LEX_STORAGE_DIR"] = tempfile.mkdtemp(prefix="lex-test-storage-")
os.environ.pop("LEX_CRASH_POINT", None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import cli  # noqa: E402
from app.collab import hub  # noqa: E402

_migrated = False


@pytest.fixture()
def seeded():
    global _migrated
    if not _migrated:
        cli.migrate()
        _migrated = True
    cli.wipe()
    return cli.seed()


@pytest.fixture()
def client(seeded):
    from app.main import app

    hub.rooms.clear()
    hub._room_locks.clear()
    from .helpers import OPEN_CLIENTS

    with TestClient(app) as c:
        yield c
        while OPEN_CLIENTS:  # never leave sockets open (a failed test must not hang teardown)
            OPEN_CLIENTS.pop().close()
