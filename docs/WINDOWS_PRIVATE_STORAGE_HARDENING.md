# Windows Private Storage Hardening Design

Status: design proposal; implementation and Windows validation are not complete.

## Scope

Protect Yuki SQLite databases containing credentials, approvals, conversations, task state, and other personal data, plus the inter-process lock used by the OAuth OS-key provider. This is defense in depth against other local Windows principals. It does not protect against malicious code running as the same user, an administrator, kernel compromise, or offline access to an unencrypted disk.

## Current gaps

- `core/sqlite_file_security.py` applies owner-only mode and pinned directory traversal on POSIX, but its Windows path checks only basic file properties. It does not inspect directory or file DACLs.
- The SQLite guard returns a pathname after closing its validation handle. SQLite subsequently opens that pathname, so validation and use are not currently pinned together.
- `core/oauth_os_key_provider.py` places its Windows lock under `tempfile.gettempdir()`; it checks that the opened leaf is not a reparse point, but does not verify the lock's DACL or parent-directory security.
- `core/portable_paths.py` selects LocalAppData for installed Windows data, but does not harden or verify existing directories. `YUKI_HOME` can redirect the data root and must be validated rather than implicitly trusted.
- Current main preserves the lexical `YUKI_HOME` path and preflights existing ancestors for symlink / Windows reparse-point attributes before desktop directory creation. This narrows accidental path redirection but remains pathname-based and does not close concurrent substitution races or verify DACLs.

## Security invariants

1. Sensitive data is stored under a dedicated Yuki per-user directory beneath the resolved LocalAppData root by default.
2. The directory is created with an explicit protected DACL. At minimum, access is limited to the current user SID, SYSTEM, and the trusted local Administrators group according to the installer/runtime threat model. Broad principals such as Everyone, Users, and Authenticated Users must not receive write, delete, ownership, or DACL-modification rights.
3. The implementation verifies the effective security descriptor and every relevant parent component. It fails closed if the DACL is null, cannot be read, contains unexpected write/delete grants, or inheritance makes the resulting access broader than policy permits.
4. Every directory component and the database/lock leaf is checked for reparse-point behavior. A reparse point is rejected unless a specifically reviewed and tested policy permits it.
5. The database file is a regular file with a single expected file identity. The database parent is not writable or replaceable by untrusted principals. SQLite WAL/SHM/journal sidecars inherit the protected parent policy.
6. The OAuth inter-process lock is located inside the same app-owned protected directory, not the shared temporary directory.
7. The validation-to-open race is closed, not merely narrowed by checking a pathname and releasing the handle.

## SQLite path-pinning requirement

Python's standard `sqlite3.connect(path)` API does not accept a previously validated Win32 file handle. The implementation must therefore use a reviewed Windows-specific strategy that keeps the validated file identity pinned for the entire SQLite connection-open operation and prevents rename/delete substitution while SQLite opens it. A candidate is to hold a Win32 handle opened with read/write sharing but without delete sharing while SQLite opens the same path, then validate file identity and security descriptor again before releasing the guard. This candidate is not accepted until Windows-specific tests prove the exact share-mode and SQLite interactions, including WAL/SHM creation and replacement attempts.

If that strategy cannot be proven across supported Windows/Python/SQLite versions, the code must fail closed for sensitive SQLite stores or move to a storage design that supports handle-based opening. Do not claim the race is fixed by a preflight ACL check alone.

## DACL implementation requirements

- Use native Windows security APIs (for example, `CreateDirectoryW` with explicit security attributes/SDDL, `GetNamedSecurityInfoW`, and access-check APIs) rather than relying on POSIX `chmod(0o700)`, which does not establish the required Windows ACL.
- Build the ACL from the current user's SID and well-known SYSTEM/Administrators SIDs; do not hardcode account names or localized group names.
- Protect the DACL from unintended inheritance where required, and verify the resulting descriptor after creation.
- Check owner, DACL presence, ACE types/flags, inherited ACEs, and effective write/delete/DACL-control rights for untrusted principals. Reject ambiguous or unsupported ACE forms rather than silently accepting them.
- Avoid changing ACLs on arbitrary pre-existing user-selected directories. For `YUKI_HOME`, either require an already compliant directory or offer an explicit, safe provisioning operation with clear failure behavior.
- Do not weaken a directory's ACL automatically if doing so could break an intentional shared deployment.

## Regression test matrix

Run on supported Windows versions and Python versions, not only POSIX CI:

- New private directory receives the intended protected DACL.
- Existing compliant directory is accepted without unnecessary ACL mutation.
- Broad write/delete ACEs, null DACLs, unexpected owners, unsafe inherited ACEs, and unqueryable descriptors fail closed.
- Unsafe parent component and reparse-point substitutions are rejected.
- Database leaf with unexpected DACL or file identity is rejected.
- Replacement/rename/delete attempts between validation and SQLite open fail while the pin is held.
- SQLite opens and writes with WAL enabled; WAL/SHM/journal files remain inside the protected directory and inherit compliant ACLs.
- OAuth lock uses the app-owned directory, rejects unsafe ACLs/reparse points, and still serializes multiple processes.
- Concurrent initialization/rotation and crash recovery preserve existing OAuth key material.
- POSIX behavior and existing POSIX regression tests remain unchanged.

Tests should use temporary per-user directories and inspect actual security descriptors. Mock-only tests are insufficient for the OS boundary. Include subprocess tests for cross-process locking and a stress test for concurrent database open/close and path-replacement attempts.

## Rollout and acceptance gates

1. Implement a small Windows ACL utility with isolated unit tests and a Windows CI matrix.
2. Integrate private-directory provisioning and validation into portable path resolution.
3. Integrate SQLite path pinning and verify WAL/SHM behavior.
4. Move the OAuth lock into the protected directory and test contention/replacement.
5. Run the complete authentication, OAuth, SQLite, desktop, and full-suite CI matrix on Windows, Linux, and macOS.
6. Obtain independent security review of the DACL policy and path-pinning implementation before marking Windows sensitive storage supported.

Until all gates pass, Windows sensitive SQLite storage and the Windows OAuth lock must be documented as not independently ACL-hardened.
