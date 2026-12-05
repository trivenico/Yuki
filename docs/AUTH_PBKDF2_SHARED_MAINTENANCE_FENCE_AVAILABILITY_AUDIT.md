# Authentication Password-KDF Critical-Section Availability Audit

**Severity:** P2 — cross-control-plane availability / unauthenticated resource amplification  
**Status:** Confirmed by source inspection; remediation not applied in this report-only change  
**Reviewed revision:** `f638bc68d07e8e901f42bec58fbbd2a185be260a`

## Finding

`BuiltInAuthService.authenticate()` performs password derivation while its database connection is open. In the production composition, `BuiltInAuthService` receives the canonical profile-wide `MaintenanceFence`; `_connect()` acquires that exclusive cross-process lease before opening SQLite and releases it only after commit/rollback and connection close.

Within that lease, authentication performs either:

- a dummy `hashlib.pbkdf2_hmac()` derivation for an unknown username, or
- a PBKDF2 derivation using the stored salt and per-account iteration count for a known, enabled, unlocked account.

The constructor permits up to 2,000,000 PBKDF2 iterations. Consequently, a login attempt can hold the global exclusive maintenance fence for the full CPU-bound derivation, not merely for its database reads and writes.

## Impact and attack path

An unauthenticated caller able to reach the login endpoint can repeatedly submit syntactically valid credentials. Each request that reaches PBKDF2 occupies the profile-wide fence. Concurrent requests do not run their derivations independently; they queue behind the same exclusive lock. Other participating stores—including conversation persistence, device pairing, inference jobs, and income-opportunity storage—cannot acquire their own leases during this interval and may fail with `MaintenanceBusyError` after the configured acquisition timeout.

A sustained stream of login attempts can therefore turn password-hash work into cross-process control-plane contention. This is broader than ordinary authentication CPU exhaustion: the work blocks unrelated local profile operations because the KDF is inside the global critical section.

Unknown-user attempts are also relevant: the dummy KDF is intentionally performed for timing equalization, but it currently runs under the same global lease.

## Evidence

- `core/auth.py`: `BuiltInAuthService._connect()` wraps the entire connection lifetime in `maintenance_fence.lease()`.
- `core/auth.py`: `authenticate()` calls PBKDF2 for both unknown-user dummy verification and known-user password verification inside `with self._connect() as db:`.
- `core/auth.py`: `password_iterations` accepts values up to 2,000,000.
- `core/maintenance_fence.py`: the fence is an exclusive OS lock; `timeout_seconds` bounds contender acquisition, not the duration of the current holder.
- `core/approval_composition.py` and the shared-fence store composition tests establish that auth and the other participating control-plane stores share the canonical fence.

## Recommended remediation

1. Keep the global fence around short database snapshots and state transitions only. Read the candidate account's salt, hash, iteration count, lockout state, and a stable credential/version marker under the fence; close the connection and release the fence before PBKDF2.
2. Perform the KDF outside the fence. For unknown users, perform the dummy derivation outside the fence as well.
3. Reacquire the fence and re-read the account before mutating lockout counters or issuing a session. Use a conditional update tied to the snapshot's credential/version marker and revalidate disabled/lockout state. If the credential or relevant state changed, fail closed or restart verification under a bounded retry policy.
4. Preserve atomic lockout-counter updates and session issuance. Do not move only the KDF out while retaining stale-row decisions; that would introduce login/disable/password-change races.
5. Add deterministic tests with a blocking KDF stub: while one authentication derivation is paused, an unrelated store using the shared fence must still complete; separately test concurrent failed attempts, successful login versus disable/revoke, unknown-user timing behavior, and credential changes during derivation.
6. Add rate limiting and bounded login concurrency at the transport boundary as defense in depth. These controls do not replace shortening the global critical section.

## Scope and limitations

This finding is specifically about PBKDF2 inside the canonical shared maintenance-fence lease. Other store methods reviewed in this pass generally acquire the lease through their SQLite connection context and perform their work as database operations; no comparable external network/provider callback was identified in the reviewed device-pairing, inference-job, income-opportunity, or conversation-store methods. This report does not claim that every authentication request will exceed the fence timeout; the impact depends on configured KDF cost, host performance, and request rate.

No code remediation or tests are included in this report-only commit.
