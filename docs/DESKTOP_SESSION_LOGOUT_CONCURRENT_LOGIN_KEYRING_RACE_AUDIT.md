# Desktop Session Logout Can Delete a Concurrently Issued Session Token

**Severity:** Low (P3)  
**Area:** Desktop authentication / cross-process session lifecycle  
**Affected code:** `ui/desktop/auth.py::DesktopSessionManager.login`, `DesktopSessionManager.logout`

## Finding

The desktop session manager stores its active bearer token in one fixed OS-keyring entry (`yuki.desktop` / `active-session`). Logout performs three separate operations:

1. Read the current token from the keyring.
2. Revoke that token in the authentication database.
3. Unconditionally delete the shared keyring entry.

These operations are not serialized across processes, and the keyring API used here does not provide compare-and-delete semantics.

If two Yuki desktop processes share the same profile/keyring, the following interleaving is possible:

1. Process A begins logout and reads token A.
2. Process A revokes token A in SQLite.
3. Process B logs in, issues token B, stores token B in the shared keyring slot, verifies it, and returns successfully.
4. Process A deletes the shared keyring slot, unknowingly deleting token B rather than the already-revoked token A.

Token B remains an unrevoked row in `auth_sessions` until its normal expiry, but its keyring reference has been removed. The concurrent login may appear to have succeeded while the shared desktop session is now absent. Any component retaining token B can still present it to `BuiltInAuthService.resolve_session()` until expiry or explicit revocation.

The reverse ordering can also make concurrent login attempts interfere: one process can replace another process's token before its read-back verification, causing the first login to revoke its own newly issued token.

## Impact

This is primarily a cross-process availability and session-lifecycle consistency defect. It can invalidate a just-completed login and leave a valid but unreferenced bearer session in the database. The current desktop authorization provider reads the shared keyring slot on each authorization decision, so the affected desktop process fails closed when the slot disappears; this finding does not establish an authorization bypass.

The race requires concurrent desktop processes using the same keyring account/profile.

## Recommendations

- Serialize login, current-session replacement, and logout across processes with a profile-scoped inter-process lock that covers the keyring and SQLite lifecycle.
- If the keyring backend cannot support atomic compare-and-delete, use a generation/versioned session-slot protocol and verify the exact token before deleting or replacing it; ensure the protocol itself is protected by the same cross-process lock.
- On logout, revoke any token that was displaced during the operation only when its exact identity is known; do not blindly delete a newly written slot.
- Add deterministic multi-process/concurrency tests that pause logout after token read/revocation, complete a second login, then resume deletion. Assert that a successful new login remains resolvable and that no unreferenced valid token is left behind.

## Scope and confidence

The race follows directly from the current read/revoke/unconditional-delete sequence and the fixed shared keyring account. No runtime exploit or test execution is claimed in this report.
