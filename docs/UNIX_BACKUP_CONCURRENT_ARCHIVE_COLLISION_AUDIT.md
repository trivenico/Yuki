# Unix Backup Archive Name Collision Under Concurrent Runs

## Finding

**Severity: Low (P3)**

`scripts/daily_backup.sh` derives the published archive name from a timestamp with one-second precision:

```sh
STAMP="$(date '+%Y%m%d_%H%M%S')"
ARCHIVE="$BACKUP_DIR/yuki-data-$STAMP.tar.gz"
TEMP_ARCHIVE="$ARCHIVE.tmp"
```

Every invocation targeting the same backup directory during the same second therefore shares both the temporary pathname and final archive pathname. There is no exclusive creation or per-invocation lock.

## Impact

Overlapping backup processes can truncate or interleave writes to the same temporary archive. One process may validate and rename the file while another is still writing it; a later rename can also replace an archive already published under that timestamp. The result can be a failed backup, a corrupt archive, or loss of the earlier completed backup with no unique per-run artifact.

This is a concurrency edge case requiring overlapping invocations in the same second and the same destination. It does not imply ordinary sequential backups collide.

## Evidence

- `scripts/daily_backup.sh` uses second-resolution `date` output for the final name.
- `TEMP_ARCHIVE` is a deterministic suffix of that shared final name.
- `tar` writes directly to the shared temporary path; no `flock`, exclusive temporary-file creation, or unique operation identifier is used.
- `mv` publishes to a deterministic final path, with no no-clobber check.
- The script validates the archive before publishing, but validation does not prevent another process from concurrently modifying the same temporary file.

## Recommended remediation

1. Create a unique temporary file in the backup directory using `mktemp` (or an equivalent exclusive-create primitive).
2. Use a collision-resistant unique final name, or fail closed if the target archive already exists.
3. Serialize backup runs with a destination-scoped lock where supported; document lock behavior and fail closed if lock acquisition fails.
4. Ensure cleanup removes only the current invocation's unique temporary file.
5. Add a concurrency regression test that launches two backups to the same destination and verifies both completed archives are distinct and independently readable.

## Scope and validation

This finding is specific to the Unix shell backup script. The Windows script has a different implementation and should receive its own platform-specific concurrency test rather than assuming identical behavior.

Static source review only. No concurrent reproduction, tests, or CI were run for this pass.
