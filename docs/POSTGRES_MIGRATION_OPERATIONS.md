# PostgreSQL migration operations

Yuki migrations are deployment operations, never API or worker startup work.

## Commands

Install the production storage extra and provision the migration DSN as a root-owned systemd credential source (mode `0600`) at the path configured by `LoadCredential=database-url:` in `yuki-migrate.service.example`. The one-shot service reads it from systemd's runtime credential directory. Do not inject it through `YUKI_DATABASE_URL`, `DATABASE_URL`, `PGPASSWORD`, a command-line argument, or the unit environment. For a read-only plan, invoke the CLI through a transient systemd unit so the same credential is delivered without exporting it:

```bash
sudo systemd-run --wait --pipe --collect \
  --unit=yuki-migrate-plan \
  --property=User=yuki-migrate \
  --property=Group=yuki-migrate \
  --property=WorkingDirectory=/opt/yuki/current \
  --property=LoadCredential=database-url:/etc/yuki/credentials/migrate-database-url \
  /opt/yuki/venv/bin/yuki-db-migrate --plan
```

After reviewing and approving the plan, run the installed one-shot service:

```bash
sudo systemctl start yuki-migrate.service
sudo systemctl status yuki-migrate.service --no-pager
```

The CLI requires exactly one explicit mode. Planning acquires the same PostgreSQL advisory lock as apply, validates the migration history and reports pending files without creating the ledger or applying SQL. Apply is intended for one controlled release/deployment job, using a dedicated migration database role. Do not place the DSN in command-line arguments, environment variables, systemd unit files, notebooks, CI logs, or source control.

Production migration connections must set `sslmode=verify-full`; the runner rejects libpq defaults and weaker modes before opening a connection. Provision the database CA bundle through the host's managed trust store and verify that the DNS name in the DSN matches the PostgreSQL server certificate. Rotate the CA/certificate and the systemd `LoadCredential` source independently, then repeat `--plan` before an approved apply. The CI-only integration service may use a local test connection through the direct migration API; do not copy its transport configuration into production.

## Safety properties

- The checked-in manifest contains the ordered security migrations 0001–0016 under `migrations/security/`; SQL is packaged into the wheel.
- Each migration is SHA-256 pinned in the durable `public.yuki_schema_migrations` ledger. Renamed, edited, unknown, or gapped history fails closed.
- A session-level advisory lock serializes concurrent migration processes.
- Each SQL file and its ledger insert execute in one transaction. A failed migration rolls back and stops the sequence.
- A database with public tables but no Yuki migration ledger is rejected. The runner never guesses a baseline or marks historical SQL as applied. Existing databases require a separately reviewed, operator-approved adoption plan.
- No migration runs automatically when the API or worker starts.

## Operational rollout

1. Take and verify a recoverable database backup.
2. Run `--plan` against the intended database and retain the output with the release record.
3. Confirm the target database, role, backup, migration diff, and release are approved.
4. Run `--apply` once from the protected deployment job.
5. Verify the ledger, service readiness, audit-chain integrity, and application smoke tests before promoting traffic.
6. If a migration fails, stop deployment and investigate. Do not manually insert ledger rows or edit an already released migration; add a forward-only migration after review.
7. Restore from backup only under the incident recovery procedure; do not assume every future migration is safely reversible.

The initial runner is deliberately strict and targets the checked-in security schema only. Expanding it to additional database domains requires adding their complete migration inventory and tests before registering them.
