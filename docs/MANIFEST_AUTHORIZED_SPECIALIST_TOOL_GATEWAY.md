# Manifest-authorized specialist tool gateway

This gateway binds specialist read-only workspace tools to the active approved
manifest. The host supplies a trusted worker-service principal; for every
invocation and immediately before every tool operation, the gateway resolves
the active manifest and intersects its effective permissions with the service
principal's permissions. The service actor identity is retained for existing
trust validation and audit. Task JSON cannot provide identity or authority.

Deactivation, revocation, digest mismatch, missing activation, and host-policy
reductions fail closed for subsequent reads. The underlying tool registry
continues to enforce trusted-principal validation, individual tool permissions,
safe paths, input bounds, and audit availability. Only workspace list/read/search
are available. No write, shell, process, network, or Git mutation tools are added.

A revocation racing an already-authorized read cannot retroactively undo that
read; each subsequent read performs a fresh authorization check. Workspace
evidence remains untrusted and is bounded before reaching the text-only provider.


Every invocation receives a UUID correlation ID and records bounded metadata events in the injected `SpecialistToolAuditStore`. The gateway records invocation start/completion/failure, per-tool authorization decisions and tool execution outcomes. Raw task text, tool arguments, workspace contents and provider prompts are excluded. Required audit writes occur before the corresponding operation; if the audit store is unavailable or at capacity, the gateway fails closed. The ledger is a bounded, hash-chained local SQLite store; its chain is tamper-evident, not cryptographically immutable against an attacker who can rewrite the entire database. Export signed checkpoints to an independently controlled immutable system for stronger forensic guarantees.


## Descriptor-relative workspace access

Workspace list/read/search now require secure descriptor-relative OS support. The tool pins the workspace root directory descriptor, opens each path component relative to that descriptor with no-follow semantics, rejects symlinks and hard-linked regular files, verifies opened file types with fstat, and reads only bounded bytes from the opened descriptor. Search traverses directory descriptors with per-directory, aggregate entry, file, depth, result and actual-byte budgets. Listing bounds directory enumeration before sorting. On platforms without the required no-follow/dir-fd/scandir support, the workspace tools fail closed rather than falling back to path-based reads.

The argument envelope is strict bounded JSON. This closes the previous path-resolution/read TOCTOU gap for symlink swaps and avoids Python tuple/non-finite-number coercion. It does not make workspace content trusted: returned content remains untrusted provider input. Hard links are rejected because a regular file with multiple links may refer to an inode also reachable outside the workspace. The workspace descriptor is explicitly closeable and has a finalizer as a fallback; hosts should close the tool adapter during runtime shutdown.
