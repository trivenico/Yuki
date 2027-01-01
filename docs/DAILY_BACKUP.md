# Daily Backup and Restore

Yuki's backup scripts create local archives of selected application data. Treat every archive as sensitive: it can contain private memory, settings, task history and credentials metadata.

## Restore

Stop Yuki before creating or restoring backups. Restore into a new, non-existent directory:

```sh
python scripts/restore_backup.py "/path/to/yuki-data-YYYYMMDD_HHMMSS.tar.gz" "/path/to/new-restore-directory"
```

On Windows, pass the ZIP archive instead. The restore utility rejects absolute paths, traversal, links, special files, duplicate members and oversized archives. It stages extraction in a temporary sibling directory and publishes it atomically without replacing an existing destination. Linux uses `renameat2(RENAME_NOREPLACE)`; Windows uses non-overwriting `os.rename`. Other platforms fail closed until an equivalent atomic primitive is implemented.

Review restored files and configuration before pointing Yuki at them.

## Operational limitations

The restore utility validates archive structure; it does not authenticate archive origin, verify a cryptographic signature, decrypt backups, or prove that running SQLite databases were captured consistently. Stop Yuki before backup creation. Encryption, authenticated manifests, database-aware online snapshots, retention policy and automated restore drills remain separate production requirements.

Keep at least one backup on a separate physical device. Do not store backups in the Git repository.
