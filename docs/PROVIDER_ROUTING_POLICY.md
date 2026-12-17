# Provider Routing Policy

This policy is an additive, deterministic decision layer. It does not replace
provider adapters or the existing HybridProvider. Provider construction and
network health checks remain in their current lifecycle owners.

## Data classifications

- `public`: a candidate for cloud routing only when the exact task is allowlisted,
  explicit task-level cloud consent is present, and the central audited
  authorization gateway approves the exact request and destination.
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

The classified path evaluates deterministic routing inputs, but caller-supplied
classification and consent are not authorization credentials. Cloud dispatch
additionally requires all three host-injected dependencies: the central
`AuthorizationGateway`, a `Principal` resolved from trusted identity state,
and the exact current policy revision. It creates a typed
`AuthorizationRequest` with action `provider:cloud_generate`, task identity,
high risk, a digest of the exact prompt, and a digest of the non-secret provider
type/model/endpoint identity. The shared gateway must durably audit the decision
before returning an allow; policy denial, stale policy, malformed requests, or
audit failure prevents cloud generation.

The base policy must independently validate the authenticated principal's permission, exact task, data classification and policy revision. Compose it with `CloudConsentAuthorizationPolicy` and `SQLiteCloudConsentStore` so the opaque approval reference is atomically consumed against the principal, task, public classification, prompt digest and destination digest before the gateway audits and returns an allow. The base policy must not infer consent from the request boolean or opaque reference alone. The gateway and principal must be injected by trusted host composition, never constructed from prompt or request payloads.

The standard provider factory does not inject these dependencies. Cloud routing
therefore remains disabled in the shipped application composition until a
verified host authorization and consent lifecycle is integrated. Interactive
terminal confirmation is an additional user interaction, not a substitute for
central authorization.

## Limits

This module does not inspect prompt contents, authenticate a consent event,
probe providers, or enforce OS/network boundaries. The host-supplied policy
must perform consent and identity validation. This PR does not claim that a
production cloud-consent UI, expiry/revocation store, or OCI identity bootstrap
has been deployed.


### One-shot consent and replay control

The host policy's consent lookup must be an atomic consume/reserve operation, not a read-only `consent exists` check. The opaque `approval_id` must identify a single-use consent grant. Before returning an allow, the policy must atomically transition that grant from active to consumed/reserved for this exact request binding (principal, task, public classification, prompt digest and provider destination digest), and reject expired, revoked, previously consumed, mismatched or concurrently claimed grants. The reservation must be durable and replay-resistant across processes and restarts. If the subsequent mandatory authorization audit fails, cloud dispatch remains denied; burning the one-shot grant in that case is acceptable and safer than making it reusable. The host must define a bounded reservation expiry and an audited recovery path for abandoned reservations. A boolean consent flag or a reusable opaque ID is insufficient. This PR defines the enforcement seam but does not include that durable consent store or implement atomic consumption; until the host policy does so, cloud routing must remain disabled in production composition.


### Reference single-use consent implementation

`core.cloud_consent_store.SQLiteCloudConsentStore` persists only SHA-256 digests of random 256-bit grant tokens and owner/task identifiers. It uses a private SQLite path and `BEGIN IMMEDIATE` conditional state transitions so only one concurrent consumer can move an active, unexpired grant to consumed. `CloudConsentAuthorizationPolicy` composes the host's permission policy with exact request-binding checks and atomic consumption. The gateway must wrap this policy so its mandatory durable audit occurs after consumption; if audit fails, dispatch is denied and the grant remains consumed. Host composition must issue grants only after an authenticated, explicit owner approval and must not expose the raw grant beyond the intended caller. This reference store is local SQLite and is not a multi-host distributed-consensus service; production multi-host deployments must use a shared strongly consistent store or keep cloud routing disabled.
