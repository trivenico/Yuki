# Windows private SQLite storage: ACL and open-handle design

**Status:** Windows sensitive SQLite storage is explicitly fail-closed pending the guarded-connection implementation and Windows adversarial acceptance suite. This document remains a design and implementation gate, not evidence that Windows ACL protection is complete.

## Current runtime containment

On Windows, `prepare_private_sqlite_path()` now raises `windows_acl_guarded_sqlite_unavailable` before creating or opening the requested database. This prevents the previous pathname-only validation from being mistaken for production protection. Sensitive SQLite-backed features that depend on this guard are consequently unavailable on Windows until the release gate below is satisfied. POSIX owner/mode behavior is unchanged.

## Summary

The previous Windows implementation only rejected a final-component symlink, checked that the opened object was a regular file with one hard link, closed the validation handle, and returned a pathname. SQLite later opened that pathname independently. Windows DACLs and the parent directory chain were not verified, leaving both an access-control gap and a validation-to-open substitution window.

A production fix must protect the whole database lifecycle, not merely validate a path once. The containment change does not implement that fix.

## Confirmed SQLite call-site inventory

The audited OAuth-hardening branch uses the shared guard in these 12 stores:

| Store | Module | Connection factory |
|---|---|---|
| Built-in authentication | core/auth.py | _connect() |
| Conversation history | core/conversation_store.py | _connect() |
| Device pairing | core/device_pairing.py | _connect() |
| Inference jobs | core/inference_jobs.py | _connect() |
| Income opportunities | core/income_opportunities.py | _connect() |
| MCP tool policy | core/mcp_tool_policy_store.py | _connect() |
| OAuth credentials | core/oauth_credential_vault.py | _connect() |
| Pending approvals | core/pending_approvals.py | _connect() |
| Approval audit | core/approval_audit.py | _connect() |
| OAuth transactions | core/oauth_transactions.py | _connect() |
| OAuth connection registry | core/oauth_connection_registry.py | _connect() |
| Workflow runs | automation/workflow_store.py | _connect() |

The Windows OAuth OS-key-provider lock is a separate sensitive file and must be moved out of the general temporary directory into the same app-owned private-storage boundary.

## Security invariants

1. **Known storage root.** Installed Windows builds use a Yuki-owned directory beneath %LOCALAPPDATA%\Yuki. An explicit YUKI_HOME override is accepted only if its ACLs pass the same validation; do not silently downgrade to a less secure path.
2. **Protected DACL.** The private Yuki storage directory has a protected DACL granting required access only to the current user, LocalSystem, and the local Administrators group. No untrusted principal may receive write, append, delete-child, delete, change-permissions, or take-ownership rights.
3. **Parent chain.** Every component from the trusted profile root to the private directory is opened and inspected without following reparse points. Parent ACLs may grant benign read/traverse rights to broader principals, but must not grant them a way to replace, rename, or delete the private directory or its ancestors.
4. **File identity.** The database is a regular disk file, not a directory, device, reparse point, or unexpected hard link. Validate its volume/file identity and security descriptor from an opened handle.
5. **No pathname race.** Keep a protective handle to the validated database open while SQLite opens and uses the pathname. The protective handle must deny delete/rename sharing while allowing SQLite's normal read/write opens. Confirm the exact SQLite VFS share flags on every supported Python/SQLite build. If the share-mode design cannot be proven compatible and race-resistant, fail closed and choose a different storage backend/implementation.
6. **Sidecars.** WAL, SHM, rollback journal, and temporary database files remain under the protected directory and inherit the intended DACL. Test their actual descriptors; do not infer this from the main database.
7. **Locking.** The OAuth key-provider lock uses the protected directory, rejects reparse points, pins the file identity while locking, and has no secrets in its contents.
8. **Fail closed.** Missing APIs, unreadable descriptors, null/unverifiable DACLs, unexpected ACE types, unsupported filesystems, and ambiguous access rules produce a stable security error. No plaintext or permissive fallback.

## Proposed implementation shape

### A. Windows security-descriptor helper

Add a small, isolated Windows-only helper using documented Win32 security APIs (through ctypes or a reviewed native wrapper):

- Resolve the current process token's user SID and the well-known SYSTEM and Administrators SIDs.
- Create the private directory with an explicit protected DACL at creation time, not by creating a permissive directory and fixing it later.
- Query owner, DACL, inheritance/protection flags, ACE types, masks, and SIDs from handles.
- Reject null DACLs, unknown/unsupported ACE forms, unexpected owners, untrusted write/delete rights, and reparse points.
- Inspect each parent component by handle. Do not rely on a string-prefix check or a single final-directory query.
- Free all LocalAlloc/security-descriptor buffers and close every handle in finally paths.

The allowlist and dangerous-access mask must be explicit constants with unit tests. Broad principals may be tolerated only for non-mutating read/traverse rights where the exact Windows access semantics are understood.

### B. Hold a database guard for the SQLite connection lifetime

Introduce one shared context-managed connection factory that:

1. Opens/creates the database with CreateFileW using reparse-point-aware flags.
2. Validates type, volume/file ID, owner and DACL from that handle.
3. Holds the handle without FILE_SHARE_DELETE while SQLite opens the same pathname.
4. Opens SQLite and verifies that the SQLite connection references the same file identity (where the platform API makes that check available).
5. Yields the SQLite connection and closes SQLite first, then the protective handle.
6. Cleans up safely on partial failure.

Refactor all 12 stores to use the common factory. Existing with self._connect() as db usage must be audited because Python's sqlite connection context manager commits/rolls back but does not itself guarantee connection closure. The wrapper must provide explicit close semantics without changing transaction behavior.

The guard's sharing behavior must be tested against the SQLite version bundled with each supported Python release. A file handle alone is not a substitute for validating the actual SQLite open mode.

### C. OAuth key-provider lock

- Store the lock under the verified private data root, not tempfile.gettempdir().
- Open without following reparse points; verify DACL and file identity.
- Keep the no-delete-share handle alive for the lock lifetime.
- Preserve cross-process LockFileEx semantics and release the byte-range lock before closing the handle.
- Add contention, crash-release, and replacement-race tests.

## Required Windows regression tests

Run on real Windows CI with temporary directories and, where required, helper subprocesses or a dedicated low-privilege test identity:

- Private directory creation produces the exact protected DACL and expected owner.
- Null DACL, broad write ACE, unexpected owner, unsafe inheritance, and untrusted delete-child rights fail closed.
- Read-only broad ACEs are handled according to the documented policy.
- Reparse-point parent and final-component attacks are rejected.
- Attempts to rename/delete/replace the database while the protective handle is held fail.
- SQLite can still open and operate on the database concurrently with the protective handle.
- The SQLite connection and guard close in the correct order on success, exception, and cancellation.
- WAL/SHM/journal sidecars have the expected DACL.
- All 12 store constructors and CRUD operations use the shared guarded connection path.
- OAuth lock contention serializes processes and replacement attempts fail.
- Windows CI tests run under a non-elevated user; administrator-only tests are not a substitute for the normal desktop threat model.

## Release gate

Windows sensitive local storage remains **not production-ready** until the implementation is merged, the Windows-specific security suite passes on the exact release commit, and an independent reviewer validates the DACL policy and SQLite sharing/race argument. A green generic Windows unit-test job alone does not satisfy this gate.

Linux/POSIX behavior is a separate gate and should not be weakened while Windows support is added.


## Consolidated threat model, path resolution, and rollout requirements

This section incorporates the distinct threat-model and rollout material from the overlapping Windows private-storage design in PR #1354. It supplements the 12-store inventory and connection-lifetime requirements above; it does not claim a runtime mitigation is implemented.

### Threat model and explicit exclusions

The intended protection is against other local Windows principals that should not be able to read, replace, rename, or delete Yuki's sensitive local database and lock files. It is defense in depth for a per-user desktop installation.

This design does not protect against:
- malicious code already executing as the same Windows user;
- a local administrator, kernel compromise, or a compromised host;
- offline access to an unencrypted disk or backups;
- an intentionally shared deployment whose operators have granted broader access.

Those exclusions must remain explicit in product/security documentation. DACL hardening is not encryption at rest and does not replace application-level tenant/owner authorization.

### Portable path resolution and YUKI_HOME policy

- Installed Windows builds should default to a dedicated Yuki directory beneath the resolved per-user LocalAppData root.
- Resolve the profile and LocalAppData roots from trusted OS APIs, not environment-variable string concatenation alone.
- Treat `YUKI_HOME` as an explicit override, not as proof of trust. Validate the entire parent chain, owner, DACL, reparse-point status, and replacement rights before using it.
- Do not silently fall back from an unsafe override to a permissive path. Return a stable security error and require an explicit operator/user correction.
- Do not automatically rewrite ACLs on arbitrary existing directories. Provision a new app-owned directory with an explicit protected DACL, or require an existing override to already satisfy policy.
- Keep path normalization, volume/file identity, and directory-handle validation coupled; string-prefix containment and a final-component check are insufficient.

### Staged rollout and acceptance

1. Implement and review the isolated Win32 security-descriptor/SID helper, with explicit ACE policy and fail-closed behavior.
2. Integrate protected-directory provisioning and full parent-chain verification into portable path resolution.
3. Implement the pinned SQLite connection lifetime and validate the exact bundled SQLite VFS share behavior.
4. Verify WAL, SHM, rollback journal, and temporary-file ACLs and replacement resistance.
5. Move the OAuth key-provider lock into the verified private root and validate cross-process locking, crash release, and replacement resistance.
6. Run the full sensitive-store, OAuth, desktop, and cross-platform suite on real non-elevated Windows runners as well as Linux/macOS.
7. Obtain independent security review of the DACL policy, parent-chain strategy, SQLite sharing argument, and threat-model exclusions before enabling the hardened support claim.

### Open-source reference provenance

PR #1354 records an Apache-2.0 reference candidate from `headroomlabs-ai/headroom`, specifically `headroom/_fileperms_windows.py`, for low-level ctypes/Win32 API declaration patterns. It is not a drop-in implementation: its owner-only DACL policy does not match Yuki's intended current-user + SYSTEM + trusted Administrators policy, and its path helpers do not establish the complete pinned parent-directory/database lifecycle. Any adaptation must retain the Apache-2.0 license and applicable NOTICE attribution, be narrowly scoped to reviewed API plumbing, and be accompanied by Yuki-specific adversarial Windows tests. No code has been copied or integrated by this documentation consolidation.
