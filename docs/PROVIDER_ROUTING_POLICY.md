# Provider Routing Policy

This policy is an additive, deterministic decision layer. It does not replace
provider adapters or the existing HybridProvider. Provider construction and
network health checks remain in their current lifecycle owners.

## Data classifications

- `public`: may be sent to cloud only when the exact task is allowlisted and
  explicit task-level cloud consent is supplied.
- `internal`, `confidential`, `restricted`: local-only in this policy.
- `unspecified`: treated as private; local-only.

If no qualified local provider exists, private or unclassified work fails closed.
There is no implicit cloud fallback.

## Capability matching

Callers provide the capabilities required by a task and the capabilities
verified for each provider. A route is rejected when the selected provider
cannot satisfy every required capability. Do not infer capabilities from model
names or marketing descriptions; populate them from adapter contracts and
measured tests.

The provider catalog is descriptive configuration metadata. Its `ready` field
means configured/CLI-present, not a successful live health probe or proof that
a remote model supports a capability. Catalog-derived routing entries are only
candidate hints. Before returning a routed adapter, the runtime must construct
the selected adapter and call its availability check; a failed check is terminal
for that selection and must not trigger an unapproved fallback. Future automatic
model selection must use authenticated policy inputs and measured runtime
evidence, not catalog readiness alone.

## Integration contract

New classified call sites should use `decide_provider_route` before dispatch.
They must supply:
- an explicit data classification derived from the application's data policy;
- the exact task identifier;
- an explicit consent result for cloud use;
- current provider availability and verified capability sets.

The legacy HybridProvider `generate_for(task, prompt)` entry point is now
local-only: an allowlist match is not proof that a payload is public or that the
user consented to export it. The default `generate(prompt)` path is also local-only.
Cloud dispatch is available only through `generate_classified(...)`, which
requires a trusted public classification, exact task allowlisting, explicit
per-task consent, provider availability, and capability coverage. Callers must
not treat caller-supplied strings as automatic DLP or consent authentication.

## Limits

This module does not inspect prompt contents, authenticate a consent event,
probe providers, or enforce OS/network boundaries. Those responsibilities
belong to the trusted application runtime and data-governance layer.
