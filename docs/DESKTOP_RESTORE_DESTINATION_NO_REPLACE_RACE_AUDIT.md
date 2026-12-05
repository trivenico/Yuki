# Desktop restore can replace a concurrently created empty destination directory

**Severity:** Low (P3)  
**Area:** Desktop encrypted backup restore publication  
**Status:** Confirmed by code-path review; regression test recommended

## Finding

`restore_encrypted_backup()` intends to preserve every destination that existed before publication, including an empty directory. It checks that the destination does not exist and creates a PREPARED receipt before publication. However, the final publication uses `stage.rename(target)`.

On POSIX, this ultimately uses `rename(2)`. A directory rename is permitted to replace an existing **empty** destination directory. Therefore another local process can create the destination directory after the existence checks (including the check in `create_restore_receipt()`) but before `stage.rename(target)`. The restore can then succeed while removing that concurrently created directory entry.

This contradicts the explicit code comment that even an empty pre-existing destination directory must never be removed. The current failure handling only runs if the rename raises; replacing an empty directory does not necessarily raise on POSIX.

## Impact

A concurrent process or user action that reserves the requested destination name with an empty directory can lose that directory when restore publishes. The staged restore replaces it without an explicit overwrite authorization. This is a narrow local race and does not permit writing outside the destination parent, but it breaks the no-clobber restore contract.

## Relevant code path

- `ui/desktop/backup.py`: restore checks `target.exists()` before staging and receipt creation.
- `ui/desktop/backup.py`: publication later calls `stage.rename(target)`.
- `ui/desktop/restore_receipts.py`: `create_restore_receipt()` also checks that the destination is absent, but this check is not atomic with publication.

## Recommendation

Use a platform-appropriate atomic **no-replace** directory publication primitive. On POSIX, use `renameat2(..., RENAME_NOREPLACE)` where supported, with a carefully designed fail-closed fallback that cannot replace an existing directory. On platforms without a suitable primitive, use an exclusive reservation protocol that is bound to the destination parent and verified at publication time; do not rely on a separate `exists()` check followed by ordinary rename.

Add a regression test that pauses immediately before publication, creates an empty destination directory, resumes restore, and verifies that restore fails, the empty directory remains intact, the staged data is not published, and the receipt records a non-published or recovery-required outcome as appropriate. Include a symlink-at-destination race test as well, ensuring the link itself is not replaced.

## Scope

This finding is separate from source pathname TOCTOU and restore receipt persistence. It concerns destination-side no-clobber semantics at the final directory publication boundary.
