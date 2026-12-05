# Restore tar member-count precheck resource-exhaustion audit

**Severity:** Medium (P2)  
**Area:** Desktop encrypted-backup restore  
**Status:** Confirmed by source review; no runtime stress test performed

## Finding

`restore_encrypted_backup()` materializes every tar member before enforcing the configured archive-entry limit:

```python
with tarfile.open(fileobj=BytesIO(plaintext), mode="r:") as archive:
    members = archive.getmembers()
    if len(members) > MAX_FILES + 1:
        raise BackupError("Backup contains too many archive entries.")
    for member in members:
        ...
```

The decrypted archive is bounded to `MAX_BACKUP_BYTES` (512 MiB), and the intended member limit is `MAX_FILES + 1` (10,001, including the manifest). However, `TarFile.getmembers()` scans the archive and constructs/caches a `TarInfo` object for every member before returning. Consequently, the limit is checked only after the potentially expensive allocation has already happened.

A crafted archive containing a very large number of small or empty entries can fit within the encrypted/decrypted byte limit while causing the restore process to allocate a large member list and associated per-entry objects. This can exhaust memory or cause severe process pressure before the explicit entry-count guard rejects the archive. The 512 MiB archive bound does not make the pre-check allocation bounded by the 10,001-entry policy.

The archive is authenticated by AES-GCM, so this is not an unauthenticated remote parsing primitive: exploitation requires a backup that can be decrypted with the supplied passphrase (for example, a malicious or corrupted backup presented to a user for restore). The issue is still relevant because restore explicitly treats backup contents as untrusted and applies structural limits.

## Impact

A user restoring a crafted backup can cause the desktop restore process to consume substantially more memory than the configured entry-count policy intends, potentially terminating the application or destabilizing the host. The failure occurs before the code reaches the per-member checks and before staging publication, so it should not overwrite an existing destination.

## Recommendation

- Iterate members lazily (for example, with `for member in archive`) and stop as soon as the count exceeds `MAX_FILES + 1`; do not call `getmembers()` on untrusted archives.
- Preserve the existing per-member path, type, duplicate, size, and manifest validation while processing the stream.
- Add a regression test that creates an archive with more than `MAX_FILES + 1` small entries and verifies restore rejects it as soon as the limit is crossed, without materializing the full member collection.
- Consider an explicit aggregate metadata/manifest bound in addition to the existing plaintext-size and per-file-count limits.

## Evidence and scope

Reviewed at PR head `2b033fad19c31a198fc872f8f52c74ba6c5ea14c`:
- `ui/desktop/backup.py`: `MAX_FILES = 10_000`
- `restore_encrypted_backup()`: `archive.getmembers()` precedes the count check and the member-processing loop.
- `_read_backup_bounded()` and authenticated decryption bound the encrypted/decrypted payload size, but do not prevent the per-member object-allocation amplification before the count check.

No tests, benchmarks, or CI jobs were run for this audit pass.