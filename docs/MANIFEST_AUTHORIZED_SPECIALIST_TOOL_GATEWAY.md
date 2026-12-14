# Manifest-authorized specialist tool gateway

The manifest-authorized read gateway binds specialist workspace reads to the
active approved manifest. The host supplies a trusted worker-service principal.
For every invocation, and immediately before every individual tool operation,
the gateway resolves the active manifest and intersects service-principal
permissions with the manifest-scoped effective permissions. The service actor
identity is retained for trusted-principal validation and audit. Task JSON
cannot provide identity or authority.

Deactivation, revocation, digest mismatch, missing activation, host-policy
reductions and missing manifest grants fail closed for subsequent reads. The
underlying `AuthorizedReadOnlyTools` registry continues to enforce trusted
principal validation, individual tool permissions, safe paths, input bounds
and audit availability. The default allow-list is limited to workspace list,
read and search. No write, shell, process, network or Git mutation tools are
added.

The request envelope is bounded and rejects duplicate JSON keys and
non-finite constants. At most five read calls are accepted. Individual and
aggregate evidence are bounded before being included in a provider prompt.
Workspace content and task text are explicitly treated as untrusted data.
Provider output is text-only and bounded.

A revocation racing an already-authorized read cannot retroactively undo that
read; every subsequent read performs a fresh authorization check. The gateway
is not a sandbox and does not grant tools beyond the active manifest and host
service principal intersection.
