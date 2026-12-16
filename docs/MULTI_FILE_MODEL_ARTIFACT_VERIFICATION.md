# Multi-file model artifact verification

`providers.model_artifact_verifier.verify_model_bundle` extends the manifest
metadata contract with bounded streaming verification of every listed file.
It checks regular-file identity, link count, declared size, SHA-256 content,
and basic mutation signals before returning a report.

On POSIX systems with directory-descriptor support, verification opens the
trusted root once and walks each path component relative to an open directory
descriptor using `O_NOFOLLOW` (and `O_DIRECTORY` for intermediate
components). This avoids re-resolving attacker-controlled path strings between
the symlink check and final file open. The root's device/inode identity is
checked after opening.

The portable fallback rejects observed symlinks and non-regular files, but
cannot provide the same race resistance on every platform. Production
deployments should use immutable/content-addressed artifact storage and a
platform-specific hardened verifier. The configured artifact root itself must
be provisioned and protected by the deployment operator; this module does not
establish its provenance or access-control policy.

## Report meaning

A successful report means the listed bytes matched the manifest at the time
they were read. It does not mean:

- the manifest publisher was trusted or the manifest was signed;
- model license or provenance claims were independently checked;
- an inference server loaded these bytes;
- a server continued using these bytes after verification; or
- the model is safe, capable, performant, or approved for production.

The report explicitly sets `loaded_model_attested` to false. For a separately
managed Ollama, llama.cpp, or other inference process, evaluation must remain
disabled until the trusted loader/supervisor attestation contract in
`docs/LOCAL_INFERENCE_ARTIFACT_ATTESTATION.md` is implemented and enforced.

This module does not download, unpack, execute, load, start, stop, activate or
switch a model. Operator authorization and a separately reviewed lifecycle
controller remain required.
