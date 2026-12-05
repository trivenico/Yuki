# PostgreSQL Migration Test Import Blocker Audit

**Severity:** Medium (P2) — CI/test-suite availability  
**Status:** Confirmed from repository tree and test/workflow source  
**Scope:** PR #1346 branch at `33e11016327c9813d6947ad412d961e69fa93b9b`, based on `main` at `e3c93bb19027bcb4e893cfab23daed54afaa81c9`

## Finding

`tests/test_postgres_migrations.py` imports `core.postgres_migrations` at module import time:

```python
from core import postgres_migrations as migrations
```

However, the complete recursive Git tree for both the PR head and its base branch contains no `core/postgres_migrations.py`, no package equivalent, and no migration SQL directory or manifest that would satisfy the test module's expected API. The only path matching `postgres_migrations` is the test file itself.

The standard CI workflow `.github/workflows/tests.yml` runs:

```sh
python -m unittest discover -s tests -v
```

Unittest discovery imports test modules. Importing this test file therefore fails before its tests execute because the imported module is absent. The test file was added by commit `6cae89b6aec6c20861937d053a04abb6e9cb3637`; the associated commit only adds the test file and does not add the implementation it imports.

## Impact

The repository's normal unit-test discovery is expected to fail on every OS runner that discovers this file. This is a CI availability/regression issue, not evidence of a PostgreSQL privilege-escalation or migration-integrity vulnerability in a running service.

The tests describe a substantial intended interface: a 16-entry migration manifest, checksum/history validation, systemd credential loading, role separation, advisory locking, and safe schema initialization. Implementing a placeholder module or deleting the tests would conceal the missing implementation rather than safely resolve it.

## Recommended remediation

1. Restore the intended `core/postgres_migrations.py` implementation and its 16 registered SQL migration files from the authoritative feature branch/commit, if one exists.
2. Review that implementation and migration SQL for role grants, search-path safety, transaction boundaries, advisory-lock lifetime, and credential-file handling.
3. Run `python -m unittest discover -s tests -v` on the supported CI matrix and confirm the migration tests execute rather than merely importing.
4. If the implementation is not ready, keep the test and implementation together in one PR; do not merge a test-only change that makes discovery fail.

## Evidence and limitations

- The recursive Git tree for the PR head and current `main` was inspected; neither contains `core/postgres_migrations.py`.
- `tests/test_postgres_migrations.py` imports that missing module at top level.
- `.github/workflows/tests.yml` invokes unittest discovery across the entire `tests` directory.
- No PostgreSQL server or migration command was executed in this audit.
- This report does not claim that PostgreSQL migration behavior was tested or that a database was modified.

**Disposition:** Confirmed integration blocker. No source implementation was fabricated because the intended schema, 16 migration SQL files, and authoritative migration implementation are absent from both inspected trees.
