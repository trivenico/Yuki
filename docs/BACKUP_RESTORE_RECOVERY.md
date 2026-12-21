# Yuki backup, restore, and recovery operations

## Status and scope

Yuki provides a local backup creator at `scripts/backup_yuki.py` and a read-only archive verifier at `scripts/verify_yuki_backup.py`.

The creator:
- Uses SQLite's online backup API for each `.db`, `.sqlite`, and `.sqlite3` file, including committed WAL contents.
- Copies ordinary regular files and rejects symlinks, hard-linked files, and special files.
- Writes a manifest containing relative paths, file sizes, file kinds, and SHA-256 digests.
- Validates the ZIP and then runs the archive verifier before publishing the archive.
- Publishes via a same-directory atomic replacement and fsyncs the archive and destination directory on POSIX.
- Applies age-based retention after a new archive has been published.

The verifier checks archive membership, path safety, manifest schema, file sizes and hashes, and SQLite `PRAGMA quick_check`. The first-party restore command re-verifies the archive, extracts into a private sibling staging directory, rechecks each extracted digest and SQLite database, and activates only into a previously absent destination directory.

**Important limitations:** SQLite files are individually consistent snapshots; the entire data directory is not a single cross-database transaction snapshot. Ordinary files can change while a backup is running; detected changes to an individual file abort that copy, but this is not a global application quiescence protocol. Backups do not include symlinks, special files, external secrets, OS credential stores, provider credentials, model weights stored outside the selected source directory, or files outside that directory. Restore does not run schema migrations, restore external credentials, or coordinate application-wide shutdown and rollback.

## Create a backup

Stop Yuki before a backup when practical, especially before backing up a directory containing multiple databases and mutable configuration. Supply the actual user-data directory and a separate backup destination:

```bash
python scripts/backup_yuki.py /path/to/YukiData /path/to/Backups --retention-days 14
```

On Windows, use the corresponding absolute paths, for example:

```powershell
python scripts/backup_yuki.py "$env:LOCALAPPDATA\Yuki" "E:\YukiBackups" --retention-days 14
```

The source and destination must be separate and neither may be nested inside the other. Retention is bounded to 1–3650 days; the default is 14 days. Retention removes old matching archive files only after successful publication. It is not a substitute for an independent off-device retention policy.

A successful command prints the archive path. Treat the archive as sensitive user data. Store it on encrypted storage with access controls; transport and off-device copies should use an approved encrypted channel. The archive itself is not encrypted by this script.

## Verify before recovery

Run the verifier against the exact archive you intend to restore:

```bash
python scripts/verify_yuki_backup.py /path/to/Backups/yuki-data-<timestamp>_<token>.zip
```

Do not restore an archive unless verification exits successfully. Preserve the original archive unchanged. For high-value data, copy it to a separate recovery workspace and verify that copy too.

Verification establishes archive integrity against its embedded manifest and checks SQLite structural integrity. It does not establish that the backup is recent, that the application can open every file, that external credentials remain valid, or that the data is semantically compatible with the currently installed Yuki version.

## Restore a verified backup

Stop all Yuki writers before restoring. Restore only into a new destination directory; the command refuses to replace an existing destination. Its basename must match the source directory name recorded in the archive.

```bash
python scripts/restore_yuki_backup.py /path/to/Backups/yuki-data-<timestamp>_<token>.zip /path/to/recovery/YukiData
```

The destination parent must already exist. Restore verifies the archive, stages the extracted files in a private sibling directory, rechecks each digest and SQLite database, fsyncs files/directories on POSIX, and publishes with an atomic no-replace directory rename on supported platforms. If the final parent-directory fsync fails after publication, the destination may already exist while crash durability is uncertain; inspect and verify it before retrying. The command does not migrate schemas, restore OS credential stores or provider secrets, or coordinate application-wide quiescence.

## Manual recovery procedure (operator-controlled)

Use this procedure for operator-controlled cutover, release migration, and rollback:

1. Stop all Yuki desktop, API, worker, scheduler, and background processes that can write to the data directory. Confirm no process is holding the databases open.
2. Preserve the current data directory as a separate rollback copy. Do not overwrite it in place.
3. Verify the chosen archive with `scripts/verify_yuki_backup.py`.
4. Extract the verified archive into a new, empty staging directory using a ZIP implementation that does not follow symlinks. The archive layout contains a top-level directory named after the original source directory. Do not extract over the live data directory.
5. Inspect the staged tree and confirm the expected databases, configuration, owner data, and file permissions. Compare the manifest inventory with the intended restore scope.
6. Check the Yuki release's migration requirements before opening the restored data with a newer application version. Do not assume database schema migrations are reversible.
7. Move the existing live directory aside, then place the staged directory at the configured data path using a same-filesystem rename where possible. Preserve the old directory until validation is complete.
8. Start Yuki in a restricted maintenance window. Run application-specific health checks and verify owner/account isolation, memory access, conversations, task state, and audit continuity before allowing normal writes.
9. If validation fails, stop all Yuki processes and restore the preserved pre-recovery directory. Record the failure and retain both the failed staged tree and logs for investigation.
10. Record the archive identifier, source release, target release, operator, validation results, and any migrations performed.

Do not mix files from different backups or manually replace individual live SQLite files while Yuki is running. A restore can reintroduce old credentials, revoked consent, deleted personal data, or stale task state; confirm the owner and security implications before making restored data available.

## Migration and rollback policy

- Back up before every release that changes persistent schemas or owner/account data.
- Keep migrations explicit, versioned, and tested against both a fresh database and a copy of the previous supported schema.
- Prefer forward migrations with transaction boundaries and durable migration records. Do not claim rollback support unless a tested reverse migration exists.
- If a migration fails, stop startup and preserve the pre-migration copy. Restore into a separate staging location first; never overwrite the only recoverable copy.
- Retain at least one recent known-good backup outside the device. Define retention and recovery-point objectives for the deployment rather than relying only on the script's local age cleanup.
- Test recovery periodically on an isolated copy. A successful backup command is not proof of a successful application restore.

## Production acceptance still required

Before this workflow is considered production-ready, add and pass:
- An application-coordinated quiescence/snapshot contract for multiple stores.
- A coordinated application shutdown/quiescence contract and tested release-specific restore/rollback exercise; the restore command provides safe extraction and staged activation but does not coordinate multi-store quiescence or schema migrations.
- Versioned schema migration/compatibility checks integrated with restore.
- Automated restore acceptance tests covering permission errors, disk exhaustion, interrupted extraction, corrupt archives, stale schemas, and rollback after startup validation failure.
- Cross-platform CI and an independent security review of archive creation and restore.
- Operational evidence for encrypted off-device storage, retention, and a tested recovery exercise.

Until those gates pass, this document describes a guarded manual recovery process, not a production restore guarantee.
