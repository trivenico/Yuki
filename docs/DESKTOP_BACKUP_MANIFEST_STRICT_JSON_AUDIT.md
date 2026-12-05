# Desktop backup manifest permissive JSON parsing audit

**Severity:** Low (P3)  
**Area:** Desktop encrypted-backup restore manifest validation  
**Status:** Confirmed by source review; no runtime test performed

## Finding

`restore_encrypted_backup()` decodes the archive manifest using ordinary `json.loads()` and accepts its schema version through set membership:

```python
stream = archive.extractfile(member)
manifest = json.loads(stream.read(2 * 1024 * 1024).decode("utf-8"))
...
if not isinstance(manifest, dict) or manifest.get("schema_version") not in {1, 2}:
    raise BackupError("Backup manifest is missing or unsupported.")
```

Python's default JSON decoder silently accepts duplicate object keys, retaining the last value. The schema-version membership check also accepts `true` and `1.0` as version 1, and `2.0` as version 2, because booleans and integral floats compare equal to integers in Python.

This means malformed or deliberately ambiguous manifests can pass the initial format gate. For example, a manifest can contain duplicate `schema_version` keys or a boolean schema version and still be interpreted as a supported format. The same permissive decoding pattern is used for the restored profile identity JSON and portable memory-key envelope JSON; the latter has an exact key-set check, but duplicate keys are already collapsed before that check.

The backup payload is AES-GCM authenticated, so this is not a way for an unauthenticated party to modify a backup in transit. It is a parser-hardening and format-canonicality issue for crafted backups supplied for restore. The current Python implementation has deterministic last-key-wins behavior, so no direct integrity-check bypass was established in this review.

## Impact

Ambiguous JSON encodings can be accepted as valid backup metadata even though they do not have a unique, canonical interpretation across parsers and tools. This increases the risk of inconsistent interpretation during future migrations, interoperability, forensic inspection, or downstream processing of the same backup.

## Recommendation

- Decode security-sensitive JSON with an `object_pairs_hook` that rejects duplicate keys, as already done by the restore-receipt parser.
- Require `schema_version` to be an actual integer and explicitly reject booleans and floats before comparing it with supported versions.
- Apply the same strict JSON helper to the backup manifest, profile identity payload, and portable memory-key envelope.
- Add tests for duplicate keys at the root and nested object levels, plus `true`, `1.0`, and `2.0` schema values.

## Evidence and scope

Reviewed at PR head `dd55b0cf1cfb96d9d2b7f4a22f01389cbb63d9c8`:
- `ui/desktop/backup.py`, `restore_encrypted_backup()`: manifest parsing at the `YUKI_BACKUP_MANIFEST.json` entry uses plain `json.loads()`.
- The supported-version gate uses `manifest.get("schema_version") not in {1, 2}` without an exact integer-type check.
- Portable memory-key envelope and profile identity parsing also use plain `json.loads()`.

No tests, benchmarks, or CI jobs were run for this audit pass.