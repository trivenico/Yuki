"""PostgreSQL-backed conversation persistence with bounded connection pooling.

The public API intentionally mirrors ConversationStore so the conversation
service can use either backend without backend-specific branching.
"""
from __future__ import annotations

from contextlib import contextmanager
import ipaddress
from urllib.parse import parse_qsl, urlsplit
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from core.conversation_store import (
    ConversationStore,
    ConversationConflict,
    ConversationNotFound,
)


class PostgresConversationStore(ConversationStore):
    """ConversationStore implementation using PostgreSQL and psycopg pooling."""

    def __init__(
        self,
        database_url: str,
        *,
        min_pool_size: int = 1,
        max_pool_size: int = 10,
        pool_timeout: float = 10.0,
    ):
        if not isinstance(database_url, str) or not database_url.strip() or len(database_url) > 4096:
            raise ValueError("database_url must be non-empty PostgreSQL connection text.")
        self._validate_database_url(database_url)
        if type(min_pool_size) is not int or type(max_pool_size) is not int:
            raise ValueError("pool sizes must be integers.")
        if not 1 <= min_pool_size <= max_pool_size <= 50:
            raise ValueError("pool sizes must satisfy 1 <= min_pool_size <= max_pool_size <= 50.")
        if not isinstance(pool_timeout, (int, float)) or isinstance(pool_timeout, bool) or not 1 <= pool_timeout <= 120:
            raise ValueError("pool_timeout must be between 1 and 120 seconds.")

        self.database_url = database_url
        self.pool = ConnectionPool(
            conninfo=database_url,
            min_size=min_pool_size,
            max_size=max_pool_size,
            timeout=float(pool_timeout),
            kwargs={"row_factory": dict_row, "autocommit": True},
            open=True,
        )
        try:
            self.pool.wait(timeout=float(pool_timeout))
            self._initialize_schema()
        except BaseException:
            # Pool startup owns background workers even before construction
            # completes. Also release them when startup is interrupted by
            # KeyboardInterrupt/SystemExit, while preserving the original
            # failure if pool cleanup itself raises.
            try:
                self.pool.close()
            except BaseException:
                pass
            raise

    @staticmethod
    def _validate_database_url(database_url: str) -> None:
        """Enforce the transport policy even when callers bypass load_config()."""
        try:
            parsed = urlsplit(database_url)
            hostname = parsed.hostname
            parsed.port  # Validate malformed and out-of-range ports.
            query = parse_qsl(parsed.query, keep_blank_values=True)
        except ValueError as exc:
            raise ValueError("database_url must be a valid PostgreSQL URL.") from exc
        if (parsed.scheme not in {"postgres", "postgresql"} or not hostname
                or parsed.username is None or parsed.password is None):
            raise ValueError("database_url must include PostgreSQL scheme, host, username, and password.")
        sslmodes = [value for key, value in query if key.lower() == "sslmode"]
        if len(sslmodes) > 1:
            raise ValueError("database_url must not contain duplicate sslmode options.")
        try:
            local_host = hostname == "localhost" or ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            local_host = hostname == "localhost"
        if not local_host and (len(sslmodes) != 1
                or sslmodes[0] not in {"require", "verify-ca", "verify-full"}):
            raise ValueError("remote PostgreSQL connections require an explicit TLS sslmode.")

    @staticmethod
    def _postgres_sql(statement: str) -> str:
        statement = statement.replace("BEGIN IMMEDIATE", "BEGIN")
        statement = statement.replace("archived=1", "archived=TRUE")
        statement = statement.replace("archived=0", "archived=FALSE")
        # Store SQL uses qmark placeholders and contains no question-mark
        # literals; psycopg uses %s placeholders.
        return statement.replace("?", "%s")

    @contextmanager
    def _connect(self):
        with self.pool.connection() as db:
            yield _PostgresConnection(db)

    def _initialize_schema(self) -> None:
        statements = [
            """CREATE TABLE IF NOT EXISTS conversations (
                conversation_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 0 CHECK(version >= 0),
                archived BOOLEAN NOT NULL DEFAULT FALSE
            )""",
            """CREATE INDEX IF NOT EXISTS idx_conversations_owner_updated
                ON conversations(owner_id, archived, updated_at DESC)""",
            """CREATE TABLE IF NOT EXISTS conversation_messages (
                message_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                sequence INTEGER NOT NULL CHECK(sequence > 0),
                role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(conversation_id, sequence),
                UNIQUE(conversation_id, idempotency_key)
            )""",
            """CREATE INDEX IF NOT EXISTS idx_conversation_messages_order
                ON conversation_messages(conversation_id, sequence)""",
            """CREATE TABLE IF NOT EXISTS conversation_generation_leases (
                conversation_id TEXT PRIMARY KEY REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL,
                lease_token TEXT NOT NULL,
                expires_at DOUBLE PRECISION NOT NULL
            )""",
            """CREATE INDEX IF NOT EXISTS idx_generation_leases_expiry
                ON conversation_generation_leases(expires_at)""",
            """CREATE TABLE IF NOT EXISTS conversation_generation_runs (
                generation_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL,
                request_id TEXT NOT NULL,
                user_message_id TEXT NOT NULL UNIQUE REFERENCES conversation_messages(message_id) ON DELETE CASCADE,
                status TEXT NOT NULL CHECK(status IN ('running', 'completed', 'interrupted', 'failed', 'cancelled')),
                checkpoint TEXT NOT NULL DEFAULT '{}',
                started_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT,
                UNIQUE(conversation_id, request_id)
            )""",
            """CREATE INDEX IF NOT EXISTS idx_generation_runs_owner_status
                ON conversation_generation_runs(owner_id, status, updated_at)""",
        ]
        # Schema DDL must be serialized across independent application
        # instances. IF NOT EXISTS is idempotent, but it does not itself provide
        # a cross-process migration lock around the full DDL sequence.
        with self.pool.connection() as connection:
            with connection.transaction():
                connection.execute(
                    "SELECT pg_advisory_xact_lock(%s)",
                    (0x59554B495343484D,),
                )
                for statement in statements:
                    connection.execute(statement)
                self._validate_schema(connection)

    @staticmethod
    def _validate_schema(connection) -> None:
        """Fail startup when pre-existing tables do not match the store contract."""
        expected = {
            "conversations": {
                "conversation_id": "text", "owner_id": "text", "title": "text",
                "created_at": "text", "updated_at": "text", "version": "integer",
                "archived": "boolean",
            },
            "conversation_messages": {
                "message_id": "text", "conversation_id": "text", "sequence": "integer",
                "role": "text", "content": "text", "idempotency_key": "text",
                "created_at": "text",
            },
            "conversation_generation_leases": {
                "conversation_id": "text", "owner_id": "text", "lease_token": "text",
                "expires_at": "double precision",
            },
            "conversation_generation_runs": {
                "generation_id": "text", "conversation_id": "text", "owner_id": "text",
                "request_id": "text", "user_message_id": "text", "status": "text",
                "checkpoint": "text", "started_at": "text", "updated_at": "text",
                "finished_at": "text",
            },
        }
        rows = connection.execute(
            """
            SELECT table_name, column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = ANY(%s)
            """,
            (list(expected),),
        ).fetchall()
        actual = {
            (row["table_name"], row["column_name"]): row["data_type"]
            for row in rows
        }
        problems = []
        for table, columns in expected.items():
            for column, data_type in columns.items():
                found = actual.get((table, column))
                if found is None:
                    problems.append(f"{table}.{column} is missing")
                elif found != data_type:
                    problems.append(
                        f"{table}.{column} has type {found}, expected {data_type}"
                    )
        if problems:
            detail = "; ".join(problems[:8])
            if len(problems) > 8:
                detail += f"; and {len(problems) - 8} more"
            raise RuntimeError(
                "PostgreSQL conversation schema is incompatible; refusing startup: "
                + detail
            )

    def close(self) -> None:
        """Close the pool during application shutdown."""
        self.pool.close()


class _PostgresConnection:
    """Small DB-API compatibility layer for the shared store implementation."""

    def __init__(self, connection):
        self._connection = connection

    def execute(self, statement: str, parameters: tuple[Any, ...] = ()):
        return self._connection.execute(
            PostgresConversationStore._postgres_sql(statement), parameters
        )

    def commit(self) -> None:
        self._connection.commit()

    def rollback(self) -> None:
        self._connection.rollback()
