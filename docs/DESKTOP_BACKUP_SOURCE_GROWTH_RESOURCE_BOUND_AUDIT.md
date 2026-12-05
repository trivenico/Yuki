# Desktop Backup Source Growth Can Bypass the Memory Bound Audit

**Severity:** Medium (P2)  
**Area:** Desktop encrypted-backup creation / resource exhaustion  
**Status:** Confirmed time-of-check/time-of-use resource-bound gap

## Finding

`create_encrypted_backup()` computes its aggregate uncompressed-size limit from pathname metadata before reading source contents:

```python
total = sum(len(item) if isinstance(item, bytes) else item.stat().st_size
            for _, item in archive_items)
if total > MAX_BACKUP_BYTES:
    raise BackupError(...)
```

Later, ordinary files are loaded in full using `item.read_bytes()`. The 512 MiB archive-size check is performed only after the payload has already been read into memory and added to the tar stream.

A source file that grows after the initial `stat()` but before `read_bytes()` can therefore exceed the size used by the preflight calculation. A concurrently growing or replaced source can cause the backup process to allocate substantially more memory than the documented 512 MiB bound before the later archive-size check rejects it (or while it continues processing).

SQLite files take a separate snapshot path, but the snapshot is also read fully with `snapshot_path.read_bytes()`; its actual snapshot size is not independently checked against the remaining aggregate budget before allocation.

## Impact and scope

This is a local resource-exhaustion / availability issue. It requires a source file to change during backup, typically through another process with write access to the selected source tree. The configured size limit is intended to keep memory use predictable, but the current preflight check does not enforce that invariant at the point of reading.

## Recommendations

- Enforce the remaining byte budget while reading, not only from an earlier pathname `stat()`.
- Open ordinary files once, validate the opened descriptor with `fstat()`, and read in bounded chunks that stop as soon as the remaining budget is exceeded.
- Apply the same explicit size/budget check to SQLite snapshots before loading or archiving them; preferably stream snapshot content into the archive with a bounded reader.
- Reconcile bytes actually read with the manifest size and aggregate budget. Do not rely on the initial inventory size as a security boundary.
- Add regression tests that mutate/grow a source file after inventory but before its read, and verify backup aborts without reading or retaining more than the configured limit.

## Audit notes

This report is separate from the source-pathname TOCTOU finding: it focuses on enforcing the resource ceiling when content size changes, even when the source path remains the same. It does not claim that an unauthenticated remote party can trigger the condition.
