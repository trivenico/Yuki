# Runner Artifact Staging and ARM64 Spawn Build Audit

Date: 2026-11-29
Reviewed revision: `abaf79c33e4fea2f121a2279aae3279ce72911b6`
Native spawn portability fix: `2143a2d3d8dc3eff2787ed7b2cac7f89cbf132b8`

## CI failure and correction

The `Native runner protocol / arm64` workflow compiled and ran the protocol and transport tests, built and inspected the static ARM64 helper, and ran the helper test. Compilation of `evaluation/linux_runner_spawn.c` then failed under `-Wall -Wextra -Werror -pedantic` for:

- an unused `remaining` local in `waitpid_bounded()`;
- assigning the caller's `const char *path` to mutable `argv[0]`.

Removed the unused local. The argv pointer is now explicitly converted for the POSIX spawn API, which accepts a mutable argv vector but does not mutate the pointed-to executable path. The executable itself continues to be launched through the pinned `/proc/self/fd/4` descriptor, not by reopening the caller-supplied path.

## Artifact-staging review

Reviewed `evaluation/runner_artifact_staging.py`, `evaluation/execution_receipts.py`, and `core/immutable_workspace_staging.py` with their regression tests.

The candidate artifact staging path:

- validates the execution manifest and exact byte length/digest;
- enforces an 8 MiB bound;
- writes to an anonymous memfd;
- applies and verifies SEAL, SHRINK, GROW, and WRITE seals;
- re-hashes the sealed bytes before returning the descriptor;
- verifies received descriptors using `pread`, without changing the shared offset.

The workspace snapshot path uses descriptor-relative traversal with no-follow opens, explicit path allowlists, rejects symlinks/hardlinks/non-regular files and cross-device entries, enforces per-file/total limits, checks source identity/metadata around copying, hashes the staged bytes, reopens and verifies the staged files, and publishes a unique snapshot directory only after staging completes.

No new artifact byte-substitution or path-traversal defect was confirmed in this static review.

## Remaining trust boundaries

- A sealed memfd proves immutable bytes, not that the receiving process is the intended runner or that the process is isolated.
- A workspace snapshot with mode 0500/0400 is not immutable against its owner or a privileged host process; execution must mount it read-only and keep the staging root private.
- The execution manifest and receipt are self-hashed records, not authenticated attestations. A protected signer/attestor and independently trusted runtime evidence are required before treating them as proof of execution.
- The workspace snapshot is a selected-file allowlist, not a complete repository checkout; callers must derive the allowlist from reviewed authorization, not user-controlled broad globs.

## Validation status

- CI log confirms protocol and transport tests and the ARM64 static-helper checks passed before the spawn compilation error.
- The two compiler diagnostics are fixed in `2143a2d3d8dc3eff2787ed7b2cac7f89cbf132b8`.
- No local test/build execution was performed during this pass.
- The new GitHub checks must complete to validate the correction.
