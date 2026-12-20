# Owner-authorized Agent Skill installation

core/verified_skill_installer.py installs only a VerifiedSkillTree returned by the Git blob verifier.

## Approval contract

The host must inject verify_owner_approval. The callback is invoked with the owner identity, operation, repository, immutable commit, selected skill path and SHA-256 digest of the complete verified resource manifest. It must check a durable, owner-authorized grant bound to every field and return the literal True. A UI confirmation boolean alone is insufficient. The installer fails closed if the verifier is missing, denies, or errors.

## Transaction contract

- Validates every resource path, collision, byte length, Git SHA shape and aggregate size again at the filesystem boundary.
- Creates a private per-user installation root and a private same-filesystem staging directory.
- Writes files exclusively (no overwrite), fsyncs each file and the staging directory, and atomically renames the completed tree into its immutable version directory.
- Uses an exclusive transaction lock to prevent concurrent installers from publishing the same root at once.
- Writes YUKI_PROVENANCE.json with owner, source commit, full tree digest and resource identities.
- Rejects reinstall of an existing immutable version; updates are separate versions and require separate approval.

## Trust boundary

Imported files remain installed_untrusted and execution_enabled=false. This installer does not activate, import, execute, or register the content with runtime skill discovery. The next integration step is a durable approval service and a separate reviewed activation policy; do not treat filesystem installation as runtime authorization.
