# Windows Backup Temporary Archive Collision Under Concurrent Runs

## Finding

**Severity: Low (P3)**

`scripts/daily_backup.bat` constructs both its archive and temporary archive paths from a timestamp formatted to one-second precision:

```powershell
$stamp=Get-Date -Format 'yyyyMMdd_HHmmss'
$archive=Join-Path $dst ('yuki-data-' + $stamp + '.zip')
$temp=$archive + '.tmp.zip'
Compress-Archive -Path (Join-Path $src '*') -DestinationPath $temp -CompressionLevel Optimal
Move-Item -LiteralPath $temp -Destination $archive
```

There is no exclusive per-invocation temporary path or destination-scoped lock. Two runs started within the same second and targeting the same backup directory therefore use the same temporary ZIP pathname and final archive pathname.

## Impact

Concurrent `Compress-Archive` invocations can contend over the same temporary file. Depending on timing and PowerShell/.NET file-sharing behavior, a run may fail while opening or writing the file, observe a file another invocation is still writing, or interfere with publication/cleanup. Both invocations' `finally` blocks also target the same temporary pathname, so one run can remove the other run's in-progress artifact.

The deterministic final name creates an additional collision at publication. This is an operational concurrency hazard, not evidence that sequential daily backups are affected.

## Evidence

- `scripts/daily_backup.bat` delegates to PowerShell and formats `$stamp` with `yyyyMMdd_HHmmss`.
- Both `$archive` and `$temp` are deterministic for a given destination and second.
- `Compress-Archive` writes directly to that shared temporary path.
- The `finally` cleanup removes that same shared path without proving ownership.
- No lock or exclusive-create primitive separates concurrent invocations.

## Recommended remediation

1. Generate a unique per-invocation temporary filename in the destination directory using a cryptographically random identifier or an exclusive-create primitive.
2. Publish to a unique final archive name, or fail closed when the intended final name already exists.
3. Serialize runs targeting the same destination with a Windows-native lock (for example, an exclusively opened lock file or named mutex).
4. Ensure cleanup deletes only the temporary file created by the current invocation.
5. Add a Windows concurrency test that starts two backup processes against the same destination and verifies that each completed archive is independently readable and neither run deletes the other's temporary artifact.

## Scope and validation

This is a platform-specific finding for the Windows batch/PowerShell implementation. It is related to, but independently actionable from, the Unix shell backup collision report: the Windows cleanup path itself can delete a shared in-progress temporary archive.

Static source review only. No Windows reproduction, tests, or CI were run for this pass.
