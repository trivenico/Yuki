# Windows Backup Silently Omits Hidden Files and Directories

**Severity:** Medium (P2)  
**Area:** Windows backup completeness / recovery  
**Status:** Confirmed by static review of the backup command

## Finding

`scripts/daily_backup.bat` creates the Windows archive with:

```powershell
Compress-Archive -Path (Join-Path $src '*') -DestinationPath $temp -CompressionLevel Optimal
```

PowerShell's `Compress-Archive` cmdlet ignores hidden files and hidden directories. Consequently, entries marked hidden in the source data directory are not included in the generated ZIP. The script then checks only that the ZIP exists and is non-empty before moving it into the completed-backup namespace. It does not detect that source entries were skipped.

The Unix implementation archives the source directory with `tar -czf`, which includes hidden entries by default. This creates a platform-specific backup completeness difference.

## Impact

A Windows user can receive a successful-backup message and retain a ZIP that silently lacks hidden application data. If Yuki or a user stores required state, metadata, or other recovery-critical content in hidden files/directories, restoring that archive will not reproduce the source directory. The omission is silent and can remain undiscovered until recovery is needed.

This finding concerns hidden filesystem entries; it does not assert that a particular currently tracked Yuki data file is hidden.

## Evidence

- `scripts/daily_backup.bat` passes the source wildcard `(Join-Path $src '*')` to `Compress-Archive`.
- Microsoft PowerShell `Compress-Archive` behavior excludes hidden files and folders.
- The script validates only existence and nonzero length, then publishes the archive.
- `scripts/daily_backup.sh` uses `tar` on the source directory; hidden entries are included by default.

## Recommendation

Use an archive implementation that explicitly includes hidden entries, such as a carefully tested .NET `System.IO.Compression.ZipArchive` traversal that enumerates the source recursively with hidden/system entries included, or a supported Windows `tar` implementation. Preserve relative paths and ensure reparse-point handling is deliberate to avoid unintentionally following links outside the source tree.

Before publishing, compare the archive's entry set against the intended source entry set (including hidden entries), and fail closed if any expected file is absent. Add a Windows regression test with both a dot-prefixed file and a file/directory carrying the Windows Hidden attribute; verify both survive extraction and that relative paths are preserved.

## Validation

Static review only. No Windows execution or restore test was performed during this audit pass.
