"""Versioned PostgreSQL schema migrations for Yuki conversation storage.

A database with pre-existing application tables and no migration ledger is
rejected. Operators must explicitly back up and migrate data; this runner never
assumes an untracked schema is equivalent to the baseline.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import uuid
from typing import Any, Mapping


MIGRATION_DIR = Path(__file__).resolve().parent / "migrations" / "postgres"
MIGRATION_FILES = ("0001_conversation_storage.sql",)
_ADVISORY_LOCK_KEY = 7_892_146_157


class MigrationError(RuntimeError):
    """A schema migration could not be applied safely."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str
    checksum: str


def load_migrations() -> tuple[Migration, ...]:
    if not MIGRATION_DIR.is_dir() or MIGRATION_DIR.is_symlink():
        raise MigrationError("PostgreSQL migration directory is unavailable")
    actual = tuple(sorted(path.name for path in MIGRATION_DIR.glob("*.sql")))
    if actual != tuple(sorted(MIGRATION_FILES)):
        raise MigrationError("PostgreSQL migration manifest mismatch")
    migrations = []
    for version, name in enumerate(MIGRATION_FILES, start=1):
        path = MIGRATION_DIR / name
        if path.is_symlink() or not path.is_file():
            raise MigrationError("PostgreSQL migration file is unavailable")
        try:
            sql = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise MigrationError("PostgreSQL migration file cannot be read") from exc
        if not sql.strip() or "\x00" in sql:
            raise MigrationError("PostgreSQL migration SQL is empty or invalid")
        migrations.append(Migration(
            version=version,
            name=name,
            sql=sql,
            checksum=hashlib.sha256(sql.encode("utf-8")).hexdigest(),
        ))
    return tuple(migrations)


def _validate_history(
    applied: dict[int, tuple[str, str]], migrations: tuple[Migration, ...],
) -> None:
    known = {item.version: item for item in migrations}
    unknown = sorted(set(applied) - set(known))
    if unknown:
        raise MigrationError(f"PostgreSQL migration history contains unknown versions: {unknown}")
    versions = sorted(applied)
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError("PostgreSQL migration history contains a version gap")
    for version, (name, checksum) in applied.items():
        item = known[version]
        if name != item.name or checksum != item.checksum:
            raise MigrationError(f"PostgreSQL migration history mismatch at version {version}")


def _row_value(row: Any, key: str) -> Any:
    if isinstance(row, Mapping):
        return row[key]
    return row[0]


def _read_history(
    connection, *, allow_untracked: bool = False,
) -> tuple[bool, dict[int, tuple[str, str]]]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT to_regclass('public.yuki_schema_migrations') AS ledger_table"
        )
        exists = _row_value(cursor.fetchone(), "ledger_table") is not None
        if not exists:
            cursor.execute(
                "SELECT tablename FROM pg_catalog.pg_tables "
                "WHERE schemaname = 'public' AND tablename <> 'yuki_schema_migrations' "
                "ORDER BY tablename"
            )
            existing = cursor.fetchall()
            if existing and not allow_untracked:
                names = ", ".join(str(_row_value(row, "tablename")) for row in existing[:8])
                raise MigrationError(
                    "untracked PostgreSQL schema detected; backup and perform an explicit baseline adoption "
                    f"before enabling migrations (found: {names})"
                )
            return False, {}
        cursor.execute(
            "SELECT version, name, checksum FROM public.yuki_schema_migrations ORDER BY version"
        )
        rows = cursor.fetchall()
        return True, {
            int(row["version"] if isinstance(row, Mapping) else row[0]): (
                str(row["name"] if isinstance(row, Mapping) else row[1]),
                str(row["checksum"] if isinstance(row, Mapping) else row[2]),
            )
            for row in rows
        }



def _schema_fingerprint(connection, schema: str) -> tuple[tuple[Any, ...], ...]:
    """Return a deterministic structural fingerprint for one PostgreSQL schema."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.relname, c.relkind FROM pg_catalog.pg_class AS c "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relkind IN ('r','p','v','m','S','f','i','I') "
            "ORDER BY c.relname, c.relkind",
            (schema,),
        )
        relations = tuple(tuple(row.values()) if isinstance(row, Mapping) else tuple(row)
                          for row in cursor.fetchall())
        cursor.execute(
            "SELECT c.relname, a.attnum, a.attname, "
            "pg_catalog.format_type(a.atttypid, a.atttypmod), a.attnotnull, "
            "COALESCE(pg_catalog.pg_get_expr(d.adbin, d.adrelid), '') "
            "FROM pg_catalog.pg_class AS c "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.oid "
            "LEFT JOIN pg_catalog.pg_attrdef AS d "
            "ON d.adrelid = c.oid AND d.adnum = a.attnum "
            "WHERE n.nspname = %s AND c.relkind IN ('r','p','v','m','f') "
            "AND a.attnum > 0 AND NOT a.attisdropped "
            "ORDER BY c.relname, a.attnum",
            (schema,),
        )
        columns = tuple(tuple(row.values()) if isinstance(row, Mapping) else tuple(row)
                        for row in cursor.fetchall())
        cursor.execute(
            "SELECT c.relname, con.conname, con.contype, "
            "pg_catalog.pg_get_constraintdef(con.oid, true) "
            "FROM pg_catalog.pg_constraint AS con "
            "JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s ORDER BY c.relname, con.conname",
            (schema,),
        )
        constraints = tuple(tuple(row.values()) if isinstance(row, Mapping) else tuple(row)
                            for row in cursor.fetchall())
        cursor.execute(
            "SELECT tbl.relname, idx.relname, pg_catalog.pg_get_indexdef(i.indexrelid) "
            "FROM pg_catalog.pg_index AS i "
            "JOIN pg_catalog.pg_class AS tbl ON tbl.oid = i.indrelid "
            "JOIN pg_catalog.pg_class AS idx ON idx.oid = i.indexrelid "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = tbl.relnamespace "
            "WHERE n.nspname = %s ORDER BY tbl.relname, idx.relname",
            (schema,),
        )
        indexes = tuple(tuple(row.values()) if isinstance(row, Mapping) else tuple(row)
                        for row in cursor.fetchall())
    return relations, columns, constraints, indexes


def adopt_existing_schema(connection, *, confirm_backup: bool = False) -> None:
    """Record the baseline only after exact structural comparison with its DDL.

    This operation does not modify application tables or data. It requires an
    explicit backup confirmation and a dedicated autocommit connection.
    """
    if type(confirm_backup) is not bool or not confirm_backup:
        raise MigrationError("explicit backup confirmation is required for baseline adoption")
    if getattr(connection, "autocommit", False) is not True:
        raise MigrationError("PostgreSQL migration connection must use autocommit mode")
    migrations = load_migrations()
    if len(migrations) != 1 or migrations[0].version != 1:
        raise MigrationError("baseline adoption supports only the reviewed initial migration")
    locked = False
    try:
        connection.execute("SELECT pg_advisory_lock(%s)", (_ADVISORY_LOCK_KEY,))
        locked = True
        ledger_exists, applied = _read_history(connection, allow_untracked=True)
        if ledger_exists:
            _validate_history(applied, migrations)
            if applied == {1: (migrations[0].name, migrations[0].checksum)}:
                return
            raise MigrationError("baseline adoption requires an empty migration ledger")
        if not applied and not _schema_fingerprint(connection, "public")[0]:
            raise MigrationError("baseline adoption requires an existing conversation schema")
        verify_schema = "yuki_verify_" + uuid.uuid4().hex
        with connection.transaction():
            connection.execute(f'CREATE SCHEMA "{verify_schema}"')
            connection.execute(f'SET LOCAL search_path TO "{verify_schema}", pg_catalog')
            connection.execute(migrations[0].sql)
            expected = _schema_fingerprint(connection, verify_schema)
            connection.execute("SET LOCAL search_path TO public, pg_catalog")
            actual = _schema_fingerprint(connection, "public")
            if actual != expected:
                raise MigrationError(
                    "existing PostgreSQL schema does not exactly match the reviewed baseline"
                )
            connection.execute(f'DROP SCHEMA "{verify_schema}" CASCADE')
            connection.execute(
                """CREATE TABLE public.yuki_schema_migrations (
                    version INTEGER PRIMARY KEY CHECK (version > 0),
                    name TEXT NOT NULL UNIQUE,
                    checksum TEXT NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}    """Return pending migrations; apply them transactionally when requested.

    The caller supplies a psycopg connection. The connection must be in
    autocommit mode so each migration and its ledger row commit atomically.
    """
    if type(apply) is not bool:
        raise ValueError("apply must be a boolean")
    if apply and getattr(connection, "autocommit", False) is not True:
        raise MigrationError("PostgreSQL migration connection must use autocommit mode")
    migrations = load_migrations()
    locked = False
    try:
        if apply:
            connection.execute("SELECT pg_advisory_lock(%s)", (_ADVISORY_LOCK_KEY,))
            locked = True
        ledger_exists, applied = _read_history(connection)
        _validate_history(applied, migrations)
        pending = tuple(item for item in migrations if item.version not in applied)
        if not apply:
            return pending
        if not ledger_exists:
            with connection.transaction():
                connection.execute(
                    """CREATE TABLE public.yuki_schema_migrations (
                        version INTEGER PRIMARY KEY CHECK (version > 0),
                        name TEXT NOT NULL UNIQUE,
                        checksum TEXT NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )"""
                )
        for item in pending:
            with connection.transaction():
                connection.execute(item.sql)
                connection.execute(
                    "INSERT INTO public.yuki_schema_migrations (version, name, checksum) "
                    "VALUES (%s, %s, %s)",
                    (item.version, item.name, item.checksum),
                )
        return ()
    finally:
        if locked:
            try:
                connection.execute("SELECT pg_advisory_unlock(%s)", (_ADVISORY_LOCK_KEY,))
            except Exception as exc:
                raise MigrationError("could not release PostgreSQL migration advisory lock") from exc
),
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )"""
            )
            connection.execute(
                "INSERT INTO public.yuki_schema_migrations (version, name, checksum) "
                "VALUES (%s, %s, %s)",
                (migrations[0].version, migrations[0].name, migrations[0].checksum),
            )
    finally:
        if locked:
            try:
                connection.execute("SELECT pg_advisory_unlock(%s)", (_ADVISORY_LOCK_KEY,))
            except Exception as exc:
                raise MigrationError("could not release PostgreSQL migration advisory lock") from exc


def migrate(connection, *, apply: bool = False) -> tuple[Migration, ...]:
    """Return pending migrations; apply them transactionally when requested.

    The caller supplies a psycopg connection. The connection must be in
    autocommit mode so each migration and its ledger row commit atomically.
    """
    if type(apply) is not bool:
        raise ValueError("apply must be a boolean")
    if apply and getattr(connection, "autocommit", False) is not True:
        raise MigrationError("PostgreSQL migration connection must use autocommit mode")
    migrations = load_migrations()
    locked = False
    try:
        if apply:
            connection.execute("SELECT pg_advisory_lock(%s)", (_ADVISORY_LOCK_KEY,))
            locked = True
        ledger_exists, applied = _read_history(connection)
        _validate_history(applied, migrations)
        pending = tuple(item for item in migrations if item.version not in applied)
        if not apply:
            return pending
        if not ledger_exists:
            with connection.transaction():
                connection.execute(
                    """CREATE TABLE public.yuki_schema_migrations (
                        version INTEGER PRIMARY KEY CHECK (version > 0),
                        name TEXT NOT NULL UNIQUE,
                        checksum TEXT NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )"""
                )
        for item in pending:
            with connection.transaction():
                connection.execute(item.sql)
                connection.execute(
                    "INSERT INTO public.yuki_schema_migrations (version, name, checksum) "
                    "VALUES (%s, %s, %s)",
                    (item.version, item.name, item.checksum),
                )
        return ()
    finally:
        if locked:
            try:
                connection.execute("SELECT pg_advisory_unlock(%s)", (_ADVISORY_LOCK_KEY,))
            except Exception as exc:
                raise MigrationError("could not release PostgreSQL migration advisory lock") from exc
