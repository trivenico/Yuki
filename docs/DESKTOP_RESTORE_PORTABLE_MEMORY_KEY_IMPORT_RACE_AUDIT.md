# Desktop Restore Concurrent Portable Memory-Key Import Race Audit

**Severity:** Low (P3)  
**Area:** Desktop encrypted-backup restore / OS keyring  
**Status:** Confirmed concurrency hazard; remediation recommended

## Finding

Portable memory-key import performs a non-atomic check-then-set against the profile-scoped OS keyring account. Concurrent restores targeting the same profile identity can both observe that the account is absent, then write different keys to the same account. Each operation verifies its own write immediately afterward, but that read-back does not reserve the account or prevent a later writer from replacing it.

Relevant implementation:

- `companion/secure_memory.py::EncryptedMemoryStore.import_key_from_encrypted_backup` reads the account with `get_password()`.
- If no value exists, it calls `set_password()`, then reads the account again and compares it with the value it attempted to store.
- `ui/desktop/backup.py::restore_encrypted_backup` invokes this helper before publishing the staged profile directory.

The keyring API used here exposes no compare-and-set primitive or cross-process lock. The current read-back check therefore proves only that the value matched at the instant of that read.

## Reproduction scenario

1. Two restore operations run concurrently using distinct authenticated backups carrying the same canonical `profile_id`.
2. The backups contain different valid memory data-encryption keys (for example, backups created on opposite sides of a memory-key rotation or from divergent copies of a profile).
3. Both operations read the same profile-scoped keyring account before either has written it and observe `None`.
4. Restore A writes key A and verifies key A.
5. Restore B writes key B and verifies key B.
6. Both restore operations may publish their separate profile directories and report success, while the keyring account contains only key B.

The profile published by restore A then has encrypted memory ciphertext that cannot be decrypted with the key currently stored for its profile identity. The reverse ordering produces the equivalent failure for restore B.

## Impact and scope

This is a local concurrency/data-availability issue, not a remote privilege-escalation path. It requires concurrent restores using the same profile identity and different valid memory keys. Restores using the same key are effectively idempotent with respect to the keyring value. The race can nevertheless produce a successful restore result for a profile whose portable encrypted memory is no longer accessible through the normal profile-scoped key lookup.

## Recommendations

- Serialize portable-key imports per profile identity across processes, not merely within one Python process.
- Use an OS-backed interprocess lock or a key-management primitive that provides atomic create-if-absent/compare-and-set semantics where available.
- If the platform keyring cannot provide an atomic operation, fail closed when concurrent import cannot be excluded; do not treat a read-back as proof of exclusive installation.
- Add a deterministic concurrency regression test with two distinct keys and a barrier between the initial reads and writes. Assert that at most one restore can publish successfully for the account, or that conflicting imports fail without publishing either profile.

## Audit notes

The existing implementation correctly avoids unsafe read-then-delete rollback because keyring APIs do not provide compare-and-delete. This finding concerns the earlier check-then-set path and its immediate verification, not that already-documented rollback limitation.
