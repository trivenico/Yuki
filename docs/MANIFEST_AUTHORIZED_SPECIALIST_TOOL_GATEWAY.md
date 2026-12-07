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
