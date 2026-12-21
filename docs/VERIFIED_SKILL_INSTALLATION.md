# Owner-authorized Agent Skill installation

core/verified_skill_installer.py installs only a VerifiedSkillTree returned by the Git blob verifier.

## Approval contract

The host must inject verify_owner_approval. The callback is invoked with the owner identity, operation, repository, immutable commit, selected skill path and SHA-256 digest of the complete verified resource manifest. It must check a durable, owner-authorized grant bound to every field and return the literal True. A UI confirmation boolean alone is insufficient. The installer fails closed if the verifier is missing, denies, or errors.

## Transaction contract

- Validates every resource path, collision, byte length, Git SHA shape and aggregate size again at the filesystem boundary. Paths are portable across Windows and POSIX: drive/alternate-stream syntax, reserved device names, trailing dots/spaces, control characters, non-NFC names and oversized components are rejected.
- Creates a private per-user installation root and a private same-filesystem staging directory.
- Writes files exclusively (no overwrite), fsyncs each file and the staging directory, and atomically renames the completed tree into its immutable version directory.
- Uses a cross-process OS advisory lock (POSIX `flock` / Windows byte-range lock) to prevent concurrent publication. The persistent lock file is not unlinked, avoiding inode-replacement races; the OS releases the lock automatically after process exit.
- Writes YUKI_PROVENANCE.json with owner, source commit, full tree digest and resource identities.
- Rejects reinstall of an existing immutable version; updates are separate versions and require separate approval.

## Trust boundary

Imported files remain installed_untrusted and execution_enabled=false. This installer does not activate, import, execute, or register the content with runtime skill discovery. The next integration step is a durable approval service and a separate reviewed activation policy; do not treat filesystem installation as runtime authorization.


## Native desktop integration

The native desktop controller uses this same local approval store only after validating its live authenticated desktop session. It first acquires and verifies a selected skill at an immutable commit, returns a metadata preview plus the verified in-memory tree, and keeps approval as a separate explicit owner action. The UI must display repository, commit, selected path, resource list and size before asking for confirmation. It must not treat a preview as consent. Hosted runtimes must not reuse this local store or a desktop actor ID as network identity.
