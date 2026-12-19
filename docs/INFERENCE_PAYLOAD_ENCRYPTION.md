# Inference payload encryption

The hosted API stores inference prompts and generated results in SQLite. These
fields are sensitive and must be encrypted before they are written to disk.

## Key bootstrap

Run this once as the same operating-system account that will run Yuki:

```bash
python scripts/initialize_inference_keys.py
```

The command explicitly initializes the existing OS credential-store provider.
It does not export key bytes or place them in environment variables, config,
SQLite, or source control. The provider uses Windows Credential Locker,
macOS Keychain, or Linux Secret Service. Linux deployments need a functioning
Secret Service session (for example, a logged-in user session or a supported
headless secret-service deployment).

The API launcher refuses to start its hosted inference service if the native
credential store is unavailable or the key set has not been initialized. It
does not silently create replacement keys. Run bootstrap before starting
the hosted web application.

## Storage and migration

- AES-256-GCM encrypts prompts and results with fresh nonces.
- Associated data binds each ciphertext to schema version, job ID, owner ID,
  and field name. Moving ciphertext between jobs, owners, or prompt/result
  columns fails authentication.
- SQLite stores a key identifier and ciphertext; plaintext columns are cleared
  after migration.
- Existing plaintext rows are migrated transactionally when the encrypted
  service is constructed. If migration or key access fails, startup fails and
  the migration transaction rolls back.
- Historical key identifiers are retained by the OS key provider so key
  rotation can continue decrypting old rows. Do not delete old keys while
  ciphertext still references them.
- A database backup is not sufficient by itself: back up the OS credential
  store using the operating system's supported secure recovery process. Test
  database and key-store restore together.

## Boundaries

This protects payloads at rest in the SQLite database. It does not encrypt
plaintext in process memory, API transport, logs, backups made outside the
supported procedure, or data after an authorized worker decrypts it. Use TLS
for remote API/device traffic, restrict OS account access, and keep prompts
and results out of logs. Hosted API composition rejects an unencrypted
InferenceJobService.

The native OS keyring implementation and SQLite file security still require
platform-specific acceptance testing before a production release. In
particular, Linux Secret Service availability and Windows credential-store /
SQLite ACL behavior must be validated on the actual deployment images.
