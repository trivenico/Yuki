# Provider Routing Policy

This policy is an additive, deterministic decision layer. It does not replace
provider adapters or the existing HybridProvider. Provider construction and
network health checks remain in their current lifecycle owners.

## Data classifications

- `public`: a candidate for cloud routing only when the exact task is allowlisted,
  explicit task-level cloud consent is present, and a trusted host authorizer
  approves the exact request and destination.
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

The legacy HybridProvider `generate_for(task, prompt)` entry point is local-only:
an allowlist match is not proof that a payload is public or that the user
consented to export it. The default `generate(prompt)` path is also local-only.

The classified path evaluates deterministic policy inputs, but those inputs are
not authorization credentials. Cloud dispatch additionally requires a
host-injected `cloud_authorizer` that independently validates the authenticated
actor, task identity, data classification, explicit consent, authorization
expiry, and destination/provider. It receives a SHA-256 digest of the exact
prompt and a non-secret provider identity, so approval can be bound to the
immutable request without exposing prompt text to the authorization audit layer.
The callback must return literal `True`; absence, denial, malformed results,
or exceptions fail closed. Do not implement this callback using caller-supplied
booleans or prompt claims.

The current provider factory does not inject a trusted cloud authorizer. Cloud
routing therefore remains disabled in the shipped application composition until
a verified host authorization path is integrated. Interactive confirmation is
not a substitute for this authorization boundary.

## Limits

This module does not inspect prompt contents, authenticate a consent event,
probe providers, or enforce OS/network boundaries. Those responsibilities
belong to the trusted application runtime and data-governance layer.
