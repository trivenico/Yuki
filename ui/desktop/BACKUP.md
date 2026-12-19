# Yuki Desktop encrypted backup and restore

The backup API in `ui.desktop.backup` creates a portable authenticated backup
using a user-supplied passphrase. It derives a 256-bit key with scrypt and
encrypts the archive with AES-256-GCM. The passphrase is never written to the
backup or stored by this module. Keep it safe: losing it makes the backup
unrecoverable.

## Current limits

- Maximum uncompressed source/archive size: 512 MiB.
- Maximum number of files: 10,000.
- Backup source must not contain symbolic links or special files.
- Backup output must be outside the source directory and must not already exist.
- Restore destination must be empty; existing data is never overwritten.
- SQLite databases are snapshotted with SQLite's backup API and integrity checked.
- All restored files are checked against the authenticated manifest.
- POSIX restores apply owner-only file permissions (`0600`) and directory permissions (`0700`); Windows uses the destination user's inherited ACLs.
- The source data is never modified by backup creation.

Install `requirements-memory-security.txt` (or the desktop extra) to provide
the cryptography package. This is a portable passphrase-encrypted archive; it
does not depend on the source computer's OS keyring.

The native desktop client now exposes a Backup & Restore tab. Backup creation asks for a passphrase twice and runs off the UI thread. Restore requires a selected backup, passphrase, and a user-selected destination folder; the active Yuki profile and its parent directories are rejected, and the destination must be empty. The passphrase fields are cleared before work begins and are not logged or persisted.
Remaining UI work: add passphrase strength guidance, cancellable progress reporting, and an end-to-end clean-device restore walkthrough. The current worker prevents window close/sign-out while an operation is running. Do not log passphrases or archive contents. Production qualification still requires large-dataset, interrupted-write, and clean-device restore tests. Restore currently writes to a separate folder and does not activate or hot-swap the restored profile.


The desktop profile backup includes the private desktop data root and the
entire configured workspace tree under `workspace/`. SQLite databases in
both roots are snapshotted using SQLite's backup API and checked during
restore. Symlinks, special files, orphan SQLite sidecars, path collisions, and
files exceeding the global archive limits are rejected. Restore writes a
separate YUKI_HOME-compatible package and does not activate or overwrite the
running profile.

## Restored profile package layout

New backups use manifest schema version 2 and restore as a `YUKI_HOME` package:
- `.yuki/` contains the desktop authentication database, task database, encrypted memory, and other files from the private desktop data root.
- `workspace/` contains the configured workspace files, including the canonical conversation database.

Choose an empty parent folder as the restore destination. To use the restored profile, configure `YUKI_HOME` to that parent folder and configure the workspace to its `workspace/` child. Yuki will then resolve its desktop profile as `YUKI_HOME/.yuki`. Restore does not change the running configuration or activate the profile automatically.

Schema version 1 backups remain readable. Their root-level desktop files are normalized into `.yuki/` during restore, while existing `workspace/` entries retain their location.


## Portable encrypted-memory option

The backup UI offers an opt-in checkbox to include the profile's memory key. When selected, key metadata is first wrapped with AES-256-GCM using a key derived from the backup passphrase and bound to the profile UUID with authenticated associated data. The wrapped value is then included in the archive, which is itself encrypted with the backup passphrase and memory-hard KDF. The raw data-encryption key is never written to the temporary plaintext tar archive, a separate file, or the restore staging directory.

On restore, the owner must enable the memory-key import checkbox. Yuki validates the backup manifest, profile identity, key metadata, and AES-GCM authentication of the restored memory ciphertext before installing the key into the destination OS keyring. Keyring collisions with a different existing key fail closed. If filesystem publication fails after a new key is installed, Yuki attempts to remove that newly created keyring entry.

Backups created without the portable-memory option remain restorable. Their memory remains dependent on the original OS keyring key; on a different computer or OS account, startup will correctly stop rather than replace or discard inaccessible memory. Keep the backup passphrase safe: it protects both profile data and the optional portable memory key.

## Profile-scoped memory keys

Each desktop profile now has a stable, non-secret UUID in `.yuki/profile_identity.json`. Its encrypted-memory key is stored in the OS credential store under a profile-specific account derived from that UUID. Existing installations migrate the original `default` key into the profile-specific account without rewriting ciphertext; the legacy key is retained so other older profiles are not broken. The profile identity is included in the encrypted backup. New profiles receive independent keys. Existing installations migrate the original shared key without re-encrypting memory, so their original key material is preserved. The optional encrypted-backup export/import path described above enables cross-device restore when selected.


## Account-owned backup privacy boundary

Account-owned backup creation and restore must go through
`core.account_backup_service.AccountBackupService`, constructed with the
same durable `AccountErasureLedger` used by account deletion. The service
takes the authenticated account owner ID from trusted session composition,
embeds it in encrypted manifest schema version 3, rejects cross-owner restore,
and checks the durable erasure tombstone before publishing restored files. The ledger holds an immediate write transaction throughout account backup/restore so a concurrent erasure request cannot race between the tombstone check and filesystem publication.
Any erasure request permanently blocks new account backups and restore,
including when the request is failed or partially blocked and needs operator
recovery.

The lower-level `ui.desktop.backup` functions remain available for legacy
local-only schema 1/2 archives and low-level tests. They do not establish
account ownership or prove that legacy archives are not copies of account
data. The existing native Backup & Restore UI has not yet been migrated to
`AccountBackupService`; until that integration is complete, do not describe
its exports as account-erasure-aware or use it as the production account
backup path. The service and low-level schema-v3 gate are implemented, but
application composition and the native UI still need to inject the canonical
ledger and authenticated session owner. Legacy unscoped archives require an explicit migration/ownership
policy before they can be restored into an account-bound environment.


## Native controller account-erasure enforcement

The native desktop controller now routes account backup creation and restore
through an injected `AccountBackupService`. It derives the owner from the
live authenticated desktop session and cannot accept an owner ID from the UI.
If the trusted service is not composed, both backup and restore fail closed;
the controller no longer falls back to the lower-level unscoped archive
functions.

The current desktop launcher has not yet been given a canonical account
erasure service backed by the OCI account control plane. Therefore backup and
restore are intentionally unavailable in that launcher build until the
authenticated cloud erasure authority can be injected and its offline/failure
semantics are defined. Do not substitute a second local ledger and describe it
as the cloud account-erasure authority: doing so would allow a cloud-side
deletion to be invisible to an offline desktop restore.

The lower-level schema 1/2 archive helpers remain for explicit local-only
migration tooling and tests. They are not a supported account backup path.
