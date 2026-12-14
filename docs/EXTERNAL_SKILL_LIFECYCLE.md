# External skill quarantine and persistent authorization

## Import and review

External skill packs are parsed as bounded data only. Import never imports
Python modules, invokes shell commands, or enables execution. Source provenance
includes repository, relative path, immutable commit SHA, content SHA-256,
format and declared license.

New records begin in `quarantined`. An operator must separately confirm
security review and license review, provide a bounded rationale, and confirm
the transition. `reviewed`, `enabled`, `disabled`, and `revoked` are
metadata lifecycle states; even `enabled` does not load or execute external
code.

## Runtime boundary

The runtime keeps an exact object-identity snapshot of trusted first-party
skills. Later registrations, installed data packs, and external skills are not
trusted because they reuse a familiar name. External skill wiring requires a
freshly rediscovered manifest whose digest matches a persistent approval record
and a trusted host-provided instance with matching declared risk.

Every external invocation also requires a fresh one-shot human approval bound
to the exact skill name and argument. The approval is consumed before dispatch,
and the shared guarded invocation runtime verifies the exact registered object.
Revocation, digest drift, identity replacement, or unavailable approval storage
fails closed.

The searchable skill catalog is discovery-only. Its compatibility `invoke`
method always rejects execution. The legacy in-process plugin loader refuses
to import modules even when a caller supplies an allowlist; Python import is
code execution, not a sandbox.

## Current limitations

The default CLI/web runtime does not automatically execute external skills.
No external Python entrypoint is imported by the catalog. Enabling external
code execution requires a separate isolated runtime, manifest-bound process
attestation, resource limits, secret scoping, audit, and operator deployment
controls; those controls are not provided by metadata approval.
