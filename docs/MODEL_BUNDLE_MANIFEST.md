# Model bundle manifest contract

Yuki now has a pure validation boundary in `providers.model_manifest` for
canonical model-bundle metadata. It validates:

- an exact versioned schema and stable candidate/provider/model identifiers;
- normalized relative POSIX paths, rejecting traversal, absolute paths, drive
  prefixes, backslashes, control characters, duplicate paths and
  case-insensitive collisions;
- NFC-normalized paths and lexically sorted file entries;
- lowercase SHA-256 digests and strict integer sizes (booleans are rejected);
- configurable file-count, per-file and aggregate size limits; and
- a deterministic SHA-256 digest over compact, key-sorted canonical JSON.

The validator is deliberately metadata-only. It does **not** establish that a
file exists, hash the file bytes, verify a publisher signature, establish
license rights, load a model, or prove which weights a separately managed
inference server consumed. A manifest digest is not a signature or trusted
attestation.

## Required next controls before activation

1. Bind the manifest to a trusted artifact store and independently verify each
   file's bytes, size and digest while preventing path and symlink races.
2. Verify a signed manifest against deployment-pinned keys with key rotation,
   revocation and anti-replay controls.
3. Verify model license and provenance using a reviewed source record; metadata
   tags alone are not a license determination.
4. Bind the inference loader/supervisor to the exact immutable artifact objects
   and issue a fresh signed loaded-artifact attestation.
5. Invalidate attestation on process restart, unload, reload, artifact change,
   key revocation or supervisor health failure.
6. Require an operator-approved lifecycle transition and a separate evaluation
   gate before a candidate can become active. Evaluation scores must never
   grant permissions or autonomously promote a model.

## Scope

This is a schema and validation foundation only. It does not replace
`providers/model_registry.py` (human-reviewed model evaluation records),
`providers/runtime_manager.py` (administrator-controlled provider selection),
or `evaluation/candidate_registry.py` (owner-scoped evaluation candidate
identity). It does not yet compose those modules into a model lifecycle
workflow. The runtime manager selects provider adapters, not verified model
artifacts. No model is downloaded, started, stopped, activated or switched by
this manifest validator.
