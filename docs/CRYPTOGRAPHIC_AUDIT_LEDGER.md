# Cryptographic audit ledger

Yuki's cryptographic audit ledger uses HMAC-SHA-256 with a key held outside the
SQLite database by a trusted OS credential store or managed KMS adapter.

- Events are canonical, bounded JSON metadata; never put credentials, prompts,
  evidence bytes, private keys or raw task output in the ledger.
- Every MAC binds a domain separator, schema version, monotonic sequence,
  key identifier, previous MAC, canonical event and UTC timestamp.
- SQLite triggers reject row updates and deletes. HMAC verification detects
  database edits, row substitution, missing interior rows and reordering.
- A valid suffix truncation cannot be detected from the database alone. Call
  `head()` periodically and store its sequence/MAC in a separately administered
  append-only system; pass that trusted value as `expected_head` during verify.
- The integrity key is independent from AES-GCM encryption keys and is never
  written to the database.
- Historical key lookup is required to verify records after key rotation.
  The current OS OAuth key provider does not yet implement HMAC key rotation;
  production rotation requires retaining old HMAC keys and a reviewed migration.
- A valid MAC does not prove that the event was authorized or truthful. The
  application must authenticate the actor and authorize the action before
  appending the event.
- A local administrator or attacker controlling both Yuki and its OS key store
  can forge new events. For stronger protection, periodically anchor the
  latest sequence and MAC in a separately administered remote append-only
  service or hardware-backed signing system.

This module is an additive keyed ledger; the legacy hash-only approval audit
chain remains for compatibility until runtime callers are migrated to an
explicit host-provided integrity key. No automatic plaintext or random-key
fallback is allowed.
