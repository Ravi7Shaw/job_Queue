"""Client API keys. Only a SHA-256 digest of each key is stored."""

from __future__ import annotations

import hashlib
import secrets

from sqlalchemy import Engine, text

KEY_PREFIX = "jqk_"


def key_digest(key: str) -> bytes:
    return hashlib.sha256(key.encode("utf-8")).digest()


def namespace_for_key(engine: Engine, key: str) -> str | None:
    """The namespace of an active key, or None if the key is unknown or revoked."""
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT namespace FROM api_keys WHERE key_digest = :d AND revoked_at IS NULL"),
            {"d": key_digest(key)},
        ).first()
    return None if row is None else str(row[0])


def create_key(engine: Engine, namespace: str) -> tuple[str, str]:
    """Create a key for a namespace. Returns (key_id, secret). The secret is shown once."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    with engine.begin() as conn:
        key_id = conn.execute(
            text("INSERT INTO api_keys (namespace, key_digest) VALUES (:ns, :d) RETURNING id"),
            {"ns": namespace, "d": key_digest(key)},
        ).scalar_one()
    return str(key_id), key


def revoke_key(engine: Engine, key_id: str) -> bool:
    with engine.begin() as conn:
        row = conn.execute(
            text(
                "UPDATE api_keys SET revoked_at = COALESCE(revoked_at, now()) "
                "WHERE id = CAST(:id AS uuid) RETURNING id"
            ),
            {"id": key_id},
        ).first()
    return row is not None
