# Yuki data backup and restore

Use the database-aware backup command while Yuki is running or stopped:

```sh
python scripts/backup_yuki.py "/path/to/YukiData" "/path/to/backup-drive" --retention-days 14
```

Windows:

```bat
python scripts\backup_yuki.py "D:\YukiData" "E:\YukiBackups" --retention-days 14
```

The daily wrapper scripts delegate to this command. Defaults remain `YUKI_HOME` (or the repository's `YukiData` directory), `YUKI_BACKUP_DIR` (or `BACKUP/YukiData`), and `YUKI_BACKUP_RETENTION_DAYS=14`. Retention is bounded to 1–3650 days.

## Consistency and safety

- SQLite databases (`.db`, `.sqlite`, `.sqlite3`) are snapshotted through Python's SQLite backup API. Committed WAL transactions are included; raw WAL/SHM/journal sidecars are not copied independently.
- Each SQLite snapshot passes `PRAGMA quick_check` before it is archived.
- Ordinary files are copied into a private staging directory. Symlinks, hard-linked files and special files fail closed.
- The ZIP archive is integrity-tested and then passed through the same full manifest/hash/archive-path/SQLite verifier used by restore operators before atomic publication. A failed snapshot or verifier rejection does not publish a completed archive. Verify an archive independently before restore with `python scripts/verify_yuki_backup.py BACKUP_FILE.zip`; this checks manifest membership, hashes, archive paths and SQLite `quick_check` without extracting untrusted paths.
- The manifest records relative paths, file sizes, SHA-256 digests and whether a file is a SQLite snapshot.
- Retention deletes only old files matching `yuki-data-*.zip` in the selected destination.
- Backups are local only. Nothing is uploaded or encrypted by Yuki; use an encrypted destination volume and keep a separate copy.

## Restore drill

1. Verify the archive with `python scripts/verify_yuki_backup.py BACKUP_FILE.zip` (and optionally `python -m zipfile -t BACKUP_FILE.zip`).
2. Extract it into a new, empty directory; do not overwrite a live Yuki workspace.
3. Check the extracted `_YUKI_BACKUP_MANIFEST.json` and verify file hashes before using the data.
4. Stop Yuki before replacing any live data. Keep the original workspace untouched until the restored copy has passed startup and application-level checks.
5. Run a restore drill regularly. A successful archive creation is not proof that the entire application can be restored.

Encrypted desktop memory uses an OS keyring-held key. The backup contains encrypted memory ciphertext but does not export the keyring secret. Use the account-bound desktop backup/export workflow and its explicit key-export consent when a portable memory restore is required. Without the matching key, ciphertext cannot be decrypted.

This tool snapshots SQLite files and copies other regular files; it does not make external provider data, OS keyrings, secrets stored outside the selected source directory, or disconnected devices part of the backup. Keep credentials and encryption keys under their separate recovery procedures.
