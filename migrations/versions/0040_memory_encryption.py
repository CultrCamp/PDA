"""0040_memory_encryption.sql

Revision ID: c4e8b2a6f1d3
Revises: d9e3a5f7b2c4
Create Date: 2026-12-28

"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from alembic import op
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap
from sqlalchemy.dialects.postgresql import BYTEA

revision = "c4e8b2a6f1d3"
down_revision = "d9e3a5f7b2c4"
branch_labels = None
depends_on = None


def _normalize_content(content: str) -> str:
    return " ".join(content.split()).casefold()


def _normalized_hash(content: str) -> str:
    return hashlib.sha256(_normalize_content(content).encode("utf-8")).hexdigest()


def _memory_aad(
    table: str,
    owner_id: UUID,
    entity_id: UUID,
    *,
    memory_id: UUID | None = None,
) -> bytes:
    return json.dumps(
        [
            "pda.memory.v1",
            table,
            str(owner_id),
            str(entity_id),
            str(memory_id) if memory_id is not None else None,
        ],
        separators=(",", ":"),
    ).encode()


def _cipher() -> Any:
    return op.get_context().config.attributes.get("cipher")


def _execute(bind: Any, statement: str, params: dict[str, Any]) -> None:
    result = bind.execute(sa.text(statement), params)
    result.close()


def _fetch_rows(bind: Any, statement: str, params: dict[str, Any] | None = None):
    result = bind.execute(sa.text(statement), params or {})
    try:
        return result.mappings().all()
    finally:
        result.close()
        # asyncpg leaves the unnamed portal open until the transaction ends;
        # close it before any ALTER TABLE on the same connection.
        _execute(bind, "CLOSE ALL", {})


def _decrypt(cipher: Any, content: bytes, key_version: int, binding: bytes) -> str:
    try:
        return cipher.decrypt(content, key_version, binding)
    except InvalidTag, InvalidUnwrap, KeyError, ValueError:
        raise RuntimeError(
            "Memory encryption key cannot decrypt stored memory content"
        ) from None


def upgrade() -> None:
    # issues #307/#316: store memory text only as AEAD ciphertext bound to its
    # row identity, and scrub deleted memory text while keeping a hash tombstone.
    bind = op.get_bind()
    cipher = _cipher()
    memory_rows = _fetch_rows(bind, "SELECT id, owner_id, content, status FROM memory")
    revision_rows = _fetch_rows(
        bind, "SELECT id, memory_id, content FROM memory_revision"
    )
    if (memory_rows or revision_rows) and cipher is None:
        raise RuntimeError(
            "Memory encryption migration requires an encryption key ring"
        )

    op.add_column(
        "memory",
        sa.Column("content_cipher", BYTEA(), nullable=True),
    )
    op.add_column(
        "memory",
        sa.Column("key_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        "memory",
        sa.Column("normalized_content_hash", sa.Text(), nullable=True),
    )
    op.add_column(
        "memory_revision",
        sa.Column("content_cipher", BYTEA(), nullable=True),
    )
    op.add_column(
        "memory_revision",
        sa.Column("key_version", sa.Integer(), nullable=True),
    )

    for row in memory_rows:
        content_hash = _normalized_hash(row["content"])
        if row["status"] == "deleted":
            _execute(
                bind,
                "UPDATE memory SET content_cipher = NULL, key_version = NULL, "
                "normalized_content_hash = :hash WHERE id = :id",
                {"hash": content_hash, "id": row["id"]},
            )
            _execute(
                bind,
                "DELETE FROM memory_revision WHERE memory_id = :id",
                {"id": row["id"]},
            )
            continue
        cipher_bytes, key_version = cipher.encrypt(
            row["content"],
            _memory_aad("memory", row["owner_id"], row["id"]),
        )
        _execute(
            bind,
            "UPDATE memory SET content_cipher = :cipher, "
            "key_version = :key_version, normalized_content_hash = :hash "
            "WHERE id = :id",
            {
                "cipher": cipher_bytes,
                "key_version": key_version,
                "hash": content_hash,
                "id": row["id"],
            },
        )

    remaining_revisions = _fetch_rows(
        bind,
        "SELECT r.id, r.memory_id, r.content, m.owner_id "
        "FROM memory_revision r JOIN memory m ON m.id = r.memory_id",
    )
    for row in remaining_revisions:
        cipher_bytes, key_version = cipher.encrypt(
            row["content"],
            _memory_aad(
                "memory_revision",
                row["owner_id"],
                row["id"],
                memory_id=row["memory_id"],
            ),
        )
        _execute(
            bind,
            "UPDATE memory_revision SET content_cipher = :cipher, "
            "key_version = :key_version WHERE id = :id",
            {
                "cipher": cipher_bytes,
                "key_version": key_version,
                "id": row["id"],
            },
        )

    _execute(bind, "CLOSE ALL", {})
    op.alter_column("memory", "normalized_content_hash", nullable=False)
    op.alter_column("memory_revision", "content_cipher", nullable=False)
    op.alter_column("memory_revision", "key_version", nullable=False)
    op.drop_constraint("memory_content_check", "memory", type_="check")
    op.drop_constraint("memory_normalized_content_check", "memory", type_="check")
    op.drop_constraint(
        "memory_revision_content_check", "memory_revision", type_="check"
    )
    op.drop_index("memory_owner_normalized", table_name="memory")
    op.drop_column("memory", "content")
    op.drop_column("memory", "normalized_content")
    op.drop_column("memory_revision", "content")
    op.create_index(
        "memory_owner_normalized",
        "memory",
        ["owner_id", "normalized_content_hash"],
    )
    op.create_check_constraint(
        "memory_content_envelope",
        "memory",
        "(content_cipher IS NULL) = (key_version IS NULL)",
    )
    op.create_check_constraint(
        "memory_content_deleted_state",
        "memory",
        "(status = 'deleted') = (content_cipher IS NULL)",
    )
    op.create_check_constraint(
        "memory_key_version_check",
        "memory",
        "key_version IS NULL OR key_version > 0",
    )
    op.create_check_constraint(
        "memory_normalized_content_hash_check",
        "memory",
        "length(normalized_content_hash) = 64",
    )
    op.create_check_constraint(
        "memory_revision_key_version_check",
        "memory_revision",
        "key_version > 0",
    )


def downgrade() -> None:
    bind = op.get_bind()
    cipher = _cipher()
    memory_rows = _fetch_rows(
        bind,
        "SELECT id, owner_id, status, content_cipher, key_version FROM memory",
    )
    revision_rows = _fetch_rows(
        bind,
        "SELECT r.id, r.memory_id, r.content_cipher, r.key_version, "
        "m.owner_id FROM memory_revision r "
        "JOIN memory m ON m.id = r.memory_id",
    )
    has_ciphertext = any(
        row["content_cipher"] is not None for row in memory_rows
    ) or bool(revision_rows)
    if has_ciphertext and cipher is None:
        raise RuntimeError(
            "Memory encryption downgrade requires an encryption key ring"
        )

    op.add_column("memory", sa.Column("content", sa.Text(), nullable=True))
    op.add_column("memory", sa.Column("normalized_content", sa.Text(), nullable=True))
    op.add_column("memory_revision", sa.Column("content", sa.Text(), nullable=True))

    for row in memory_rows:
        if row["content_cipher"] is None:
            content = "(deleted)"
        else:
            content = _decrypt(
                cipher,
                bytes(row["content_cipher"]),
                row["key_version"],
                _memory_aad("memory", row["owner_id"], row["id"]),
            )
        _execute(
            bind,
            "UPDATE memory SET content = :content, "
            "normalized_content = :normalized WHERE id = :id",
            {
                "content": content,
                "normalized": _normalize_content(content),
                "id": row["id"],
            },
        )

    for row in revision_rows:
        if row["content_cipher"] is None:
            raise RuntimeError("Memory revision ciphertext is missing")
        content = _decrypt(
            cipher,
            bytes(row["content_cipher"]),
            row["key_version"],
            _memory_aad(
                "memory_revision",
                row["owner_id"],
                row["id"],
                memory_id=row["memory_id"],
            ),
        )
        _execute(
            bind,
            "UPDATE memory_revision SET content = :content WHERE id = :id",
            {"content": content, "id": row["id"]},
        )

    _execute(bind, "CLOSE ALL", {})
    op.drop_constraint(
        "memory_revision_key_version_check", "memory_revision", type_="check"
    )
    op.drop_constraint("memory_normalized_content_hash_check", "memory", type_="check")
    op.drop_constraint("memory_key_version_check", "memory", type_="check")
    op.drop_constraint("memory_content_deleted_state", "memory", type_="check")
    op.drop_constraint("memory_content_envelope", "memory", type_="check")
    op.drop_index("memory_owner_normalized", table_name="memory")
    op.alter_column("memory", "content", nullable=False)
    op.alter_column("memory", "normalized_content", nullable=False)
    op.alter_column("memory_revision", "content", nullable=False)
    op.drop_column("memory", "content_cipher")
    op.drop_column("memory", "key_version")
    op.drop_column("memory", "normalized_content_hash")
    op.drop_column("memory_revision", "content_cipher")
    op.drop_column("memory_revision", "key_version")
    op.create_index(
        "memory_owner_normalized",
        "memory",
        ["owner_id", "normalized_content"],
    )
    op.create_check_constraint(
        "memory_content_check",
        "memory",
        "length(content) BETWEEN 1 AND 4000",
    )
    op.create_check_constraint(
        "memory_normalized_content_check",
        "memory",
        "length(normalized_content) >= 1",
    )
    op.create_check_constraint(
        "memory_revision_content_check",
        "memory_revision",
        "length(content) BETWEEN 1 AND 4000",
    )
