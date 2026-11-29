"""Checksum-verified PostgreSQL schema migration runner."""
from __future__ import annotations
from dataclasses import dataclass
import argparse, hashlib, os, re, sys
from pathlib import Path

class MigrationError(RuntimeError):
    """Unsafe migration state or failed migration operation."""

@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str
    checksum: str

MIGRATION_FILES = tuple(f"{i:04d}_{n}.sql" for i,n in enumerate((
    "conversations","conversations_owner_index","messages","messages_sequence_constraint",
    "messages_idempotency_constraint","messages_order_index","generation_leases",
    "generation_lease_expiry_index","generation_runs","generation_run_message_constraint",
    "generation_run_request_constraint","generation_run_owner_index","conversation_foreign_keys",
    "message_foreign_keys","conversation_checks","generation_run_checks"),1))
_DIR=Path(__file__).with_name("postgres_migrations")
_LOCK=0x59554B494D494752
_ROLE=re.compile(r"[a-z_][a-z0-9_]{0,62}\Z")

def load_migrations():
    try: actual=tuple(sorted(p.name for p in _DIR.iterdir() if p.is_file() and p.suffix==".sql"))
    except OSError as e: raise MigrationError("migration directory unavailable") from e
    if actual!=MIGRATION_FILES: raise MigrationError("migration manifest mismatch")
    result=[]
    for version,name in enumerate(MIGRATION_FILES,1):
        try: sql=(_DIR/name).read_text(encoding="utf-8")
        except (OSError,UnicodeError) as e: raise MigrationError(f"cannot read migration {name}") from e
        if not sql.strip() or "\x00" in sql: raise MigrationError(f"invalid migration {name}")
        result.append(Migration(version,name,sql,hashlib.sha256(sql.encode()).hexdigest()))
    return tuple(result)

def _validate_history(applied,migrations):
    known={m.version:m for m in migrations}
    if any(type(v) is not int or v not in known for v in applied): raise MigrationError("unknown migration version")
    versions=sorted(applied)
    if versions!=list(range(1,len(versions)+1)): raise MigrationError("migration history gap")
    for v,(name,digest) in applied.items():
        if (name,digest)!=(known[v].name,known[v].checksum): raise MigrationError(f"migration history mismatch at version {v}")

def _validate_executor_role(cursor):
    cursor.execute("SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls FROM pg_roles WHERE rolname=current_user")
    row=cursor.fetchone()
    if row is None or len(row)!=6 or row[0] is not True or any(x is not False for x in row[1:]): raise MigrationError("executor must be a dedicated non-escalating LOGIN role")

def _validate_owner_role(cursor,owner_role):
    if type(owner_role) is not str or not _ROLE.fullmatch(owner_role): raise MigrationError("invalid schema owner role")
    cursor.execute("SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls FROM pg_roles WHERE rolname=%s",(owner_role,))
    row=cursor.fetchone()
    if row is None: raise MigrationError("schema owner role does not exist")
    if len(row)!=6 or row[0] is not False or any(x is not False for x in row[1:]): raise MigrationError("schema owner role must be NOLOGIN and non-escalating")

def _ensure_safe_initialization(cursor):
    cursor.execute("SELECT to_regclass('public.yuki_schema_migrations')")
    row=cursor.fetchone()
    if row and row[0] is not None: return
    cursor.execute("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname='public' AND tablename<>'yuki_schema_migrations' ORDER BY tablename")
    if cursor.fetchall(): raise MigrationError("refusing to initialize non-empty schema without migration ledger")

def _reset_role_or_close_connection(cursor,connection):
    try: cursor.execute("RESET ROLE")
    except BaseException:
        try: connection.close()
        except BaseException: pass
        raise

def _read_history(cursor):
    cursor.execute('SELECT version,name,checksum FROM public.yuki_schema_migrations ORDER BY version')
    return {int(v):(str(n),str(c)) for v,n,c in cursor.fetchall()}

def migrate(connection,*,apply=False,owner_role=None):
    if type(apply) is not bool: raise ValueError("apply must be boolean")
    migrations=load_migrations(); cursor=connection.cursor(); locked=False; primary=None
    try:
        if apply or owner_role is not None:
            _validate_executor_role(cursor)
            _validate_owner_role(cursor,owner_role or "yuki_schema_owner")
        cursor.execute("SELECT pg_advisory_lock(%s)",(_LOCK,)); locked=True
        _ensure_safe_initialization(cursor)
        cursor.execute("SELECT to_regclass('public.yuki_schema_migrations')"); row=cursor.fetchone()
        applied=_read_history(cursor) if row and row[0] is not None else {}
        _validate_history(applied,migrations)
        pending=tuple(m.version for m in migrations if m.version not in applied)
        if not apply or not pending: return pending
        cursor.execute(f'SET ROLE "{owner_role or "yuki_schema_owner"}"')
        with connection.transaction():
            with connection.cursor() as ledger_cursor:
                ledger_cursor.execute("""CREATE TABLE IF NOT EXISTS public.yuki_schema_migrations (
                    version INTEGER PRIMARY KEY CHECK(version>0), name TEXT NOT NULL UNIQUE,
                    checksum CHAR(64) NOT NULL CHECK(checksum ~ '^[0-9a-f]{64}        return pending
    except BaseException as e:
        primary=e; raise
    finally:
        cleanup=None
        if locked:
            try:
                cursor.execute("SELECT pg_advisory_unlock(%s)",(_LOCK,))
                row=cursor.fetchone()
                if row is not None and row[0] is not True: raise MigrationError("advisory unlock not confirmed")
            except BaseException as e: cleanup=e
        try: _reset_role_or_close_connection(cursor,connection)
        except BaseException as e:
            if cleanup is None: cleanup=e
        try: cursor.close()
        except BaseException as e:
            if cleanup is None: cleanup=e
        if primary is None and cleanup is not None: raise cleanup

def _credential_dsn():
    directory=os.environ.get("CREDENTIALS_DIRECTORY"); env=os.environ.get("YUKI_DATABASE_URL")
    if directory and env: raise MigrationError("ambiguous database credential sources")
    if directory:
        try: value=(Path(directory)/"database-url").read_text(encoding="utf-8").strip()
        except (OSError,UnicodeError) as e: raise MigrationError("systemd database credential unavailable") from e
    else: value=env
    if not isinstance(value,str) or not value.strip() or len(value)>4096 or "\n" in value or "\r" in value: raise MigrationError("database credential missing or invalid")
    return value.strip()

def main(argv=None):
    parser=argparse.ArgumentParser(prog="yuki-db-migrate"); group=parser.add_mutually_exclusive_group()
    group.add_argument("--plan",action="store_true"); group.add_argument("--apply",action="store_true")
    parser.add_argument("--owner-role",default="yuki_schema_owner"); args=parser.parse_args(argv)
    try:
        try:
            dsn=_credential_dsn()
        except MigrationError as exc:
            parser.error(str(exc))
        import psycopg
        conn=psycopg.connect(dsn,autocommit=True)
        try: pending=migrate(conn,apply=args.apply,owner_role=args.owner_role)
        finally: conn.close()
        print(f"PostgreSQL migrations {'applied' if args.apply else 'pending'}: {','.join(map(str,pending)) or 'none'}")
        return 0
    except BaseException as e:
        if isinstance(e,(KeyboardInterrupt,SystemExit)): raise
        print(f"PostgreSQL migration failed ({type(e).__name__}); details redacted",file=sys.stderr); return 1

if __name__=="__main__": raise SystemExit(main())
),
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        for item in migrations:
            if item.version not in pending: continue
            with connection.transaction():
                with connection.cursor() as migration_cursor:
                    migration_cursor.execute("SET LOCAL search_path = pg_catalog, public, pg_temp")
                    migration_cursor.execute(item.sql)
                    migration_cursor.execute("INSERT INTO public.yuki_schema_migrations(version,name,checksum) VALUES(%s,%s,%s)",(item.version,item.name,item.checksum))
        return pending
    except BaseException as e:
        primary=e; raise
    finally:
        cleanup=None
        if locked:
            try:
                cursor.execute("SELECT pg_advisory_unlock(%s)",(_LOCK,))
                row=cursor.fetchone()
                if row is not None and row[0] is not True: raise MigrationError("advisory unlock not confirmed")
            except BaseException as e: cleanup=e
        try: _reset_role_or_close_connection(cursor,connection)
        except BaseException as e:
            if cleanup is None: cleanup=e
        try: cursor.close()
        except BaseException as e:
            if cleanup is None: cleanup=e
        if primary is None and cleanup is not None: raise cleanup

def _credential_dsn():
    directory=os.environ.get("CREDENTIALS_DIRECTORY"); env=os.environ.get("YUKI_DATABASE_URL")
    if directory and env: raise MigrationError("ambiguous database credential sources")
    if directory:
        try: value=(Path(directory)/"database-url").read_text(encoding="utf-8").strip()
        except (OSError,UnicodeError) as e: raise MigrationError("systemd database credential unavailable") from e
    else: value=env
    if not isinstance(value,str) or not value.strip() or len(value)>4096 or "\n" in value or "\r" in value: raise MigrationError("database credential missing or invalid")
    return value.strip()

def main(argv=None):
    parser=argparse.ArgumentParser(prog="yuki-db-migrate"); group=parser.add_mutually_exclusive_group()
    group.add_argument("--plan",action="store_true"); group.add_argument("--apply",action="store_true")
    parser.add_argument("--owner-role",default="yuki_schema_owner"); args=parser.parse_args(argv)
    try:
        dsn=_credential_dsn()
        import psycopg
        conn=psycopg.connect(dsn,autocommit=True)
        try: pending=migrate(conn,apply=args.apply,owner_role=args.owner_role)
        finally: conn.close()
        print(f"PostgreSQL migrations {'applied' if args.apply else 'pending'}: {','.join(map(str,pending)) or 'none'}")
        return 0
    except BaseException as e:
        if isinstance(e,(KeyboardInterrupt,SystemExit)): raise
        print(f"PostgreSQL migration failed ({type(e).__name__}); details redacted",file=sys.stderr); return 1

if __name__=="__main__": raise SystemExit(main())
