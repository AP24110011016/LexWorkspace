"""Passwords (Argon2id), JWT access tokens bound to server-side sessions, AES-256-GCM envelope encryption."""
from __future__ import annotations

import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import settings

_ph = PasswordHasher()  # Argon2id with library defaults


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


# ------------------------------------------------------------------ tokens
JWT_ALG = "HS256"


def create_access_token(user_id: str, session_id: str, expires_at: datetime) -> str:
    payload = {
        "sub": user_id,
        "sid": session_id,
        "iat": int(datetime.now(timezone.utc).timestamp()),
        "exp": int(expires_at.timestamp()),
        "typ": "access",
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=JWT_ALG)


def decode_access_token(token: str) -> dict:
    """Raises jwt.PyJWTError on any problem (bad signature, expired, wrong type)."""
    payload = jwt.decode(token, settings.jwt_secret, algorithms=[JWT_ALG], options={"require": ["exp", "sub", "sid"]})
    if payload.get("typ") != "access":
        raise jwt.InvalidTokenError("wrong token type")
    return payload


def session_expiry() -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_minutes)


def new_secret_token() -> tuple[str, str]:
    """Returns (token for the link, sha256 hash to store). Only the hash is persisted."""
    token = secrets.token_urlsafe(32)
    return token, hashlib.sha256(token.encode()).hexdigest()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ------------------------------------------------------------------ encryption
# Envelope encryption: each stored object gets a random 256-bit data key (DEK). Content is
# encrypted with AES-256-GCM under the DEK; the DEK is encrypted ("wrapped") with the master key
# (KEK) from LEX_MASTER_KEY. Associated data binds the ciphertext to its record id, so a blob
# copied onto another record fails authentication.
NONCE = 12


def new_dek() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def wrap_dek(dek: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE)
    return nonce + AESGCM(settings.master_key).encrypt(nonce, dek, b"dek:" + aad)


def unwrap_dek(wrapped: bytes, aad: bytes) -> bytes:
    return AESGCM(settings.master_key).decrypt(wrapped[:NONCE], wrapped[NONCE:], b"dek:" + aad)


def encrypt(dek: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE)
    return nonce + AESGCM(dek).encrypt(nonce, plaintext, aad)


def decrypt(dek: bytes, blob: bytes, aad: bytes) -> bytes:
    return AESGCM(dek).decrypt(blob[:NONCE], blob[NONCE:], aad)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
