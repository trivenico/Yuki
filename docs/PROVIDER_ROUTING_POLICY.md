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

The authorization policy and grant service depend on the `CloudConsentStore`
contract, not directly on a database. `SQLiteCloudConsentStore` is the current
single-host reference implementation and provides atomic single-use consumption
across processes sharing its database file. It is not a distributed-consensus
store and must not be shared across independent hosts over a network filesystem.
A multi-worker OCI deployment can use `PostgresCloudConsentStore`, which applies conditional state transitions in PostgreSQL and uses the database clock for expiry. It must be provisioned by trusted host composition and validated against the deployment database with concurrent consume/revoke tests before cloud routing is enabled. The adapter is not enabled by default.

## Limits

This module does not inspect prompt contents, authenticate a consent event,
probe providers, or enforce OS/network boundaries. The host-supplied policy
must perform consent and identity validation. This PR does not claim that a
production cloud-consent UI, expiry/revocation store, or OCI identity bootstrap
has been deployed.


### One-shot consent and replay control

The consent lookup must be an atomic consume operation, not a read-only `consent exists` check. The opaque `approval_id` identifies a single-use grant bound to principal, task, public classification, prompt digest and provider destination digest. Expired, revoked, consumed, mismatched or concurrently claimed grants are rejected. If mandatory authorization audit fails after consumption, dispatch is denied and the grant remains burned.


### Reference single-use consent implementation

`core.cloud_consent_store.SQLiteCloudConsentStore` persists only SHA-256 digests of random 256-bit grant tokens and owner/task identifiers. It uses a private SQLite path and `BEGIN IMMEDIATE` conditional state transitions so only one concurrent consumer can move an active, unexpired grant to consumed. `CloudConsentAuthorizationPolicy` composes the host's permission policy with exact request-binding checks and atomic consumption. The gateway must wrap this policy so its mandatory durable audit occurs after consumption; if audit fails, dispatch is denied and the grant remains consumed. Host composition must issue grants only after an authenticated, explicit owner approval and must not expose the raw grant beyond the intended caller. This reference store is local SQLite and is not a multi-host distributed-consensus service; production multi-host deployments must use a shared strongly consistent store or keep cloud routing disabled.


### Owner-approved grant lifecycle service

`CloudConsentGrantService` is the trusted host-side issuance/revocation seam. It accepts only a human `Principal`, calls an injected verifier that must return literal `True` after checking authenticated UI/session evidence for the exact request binding, and writes a durable audit event before issuing the bearer grant. A caller-provided boolean is not accepted as approval evidence. Revocation is owner-scoped and audited. The verifier and audit sink are security-critical host integrations; this class is not itself an HTTP endpoint or identity provider. Do not expose it directly to untrusted request bodies. The SQLite store remains single-host only. `PostgresCloudConsentStore` is the shared multi-worker adapter; production must still supply authenticated PostgreSQL credentials, backups, network/TLS policy, migrations and operational monitoring through trusted host composition. Cloud routing remains disabled in the default application factory.


### PostgreSQL multi-worker adapter

`PostgresCloudConsentStore` implements the same contract using the optional
`production-storage` dependency. Grant issuance, consumption and revocation
use PostgreSQL transactions and conditional updates; the database clock is the
authority for expiry, avoiding worker-clock skew. The integration tests in
`tests/test_postgres_cloud_consent_store.py` are opt-in and require
`YUKI_TEST_POSTGRES_URL` to reference a disposable PostgreSQL database. They
exercise independent connection pools and competing consumers. These tests
must pass against the actual OCI database configuration before cloud routing
is enabled. The adapter requires `sslmode=verify-full` in its PostgreSQL URI by
default, so libpq validates both the server certificate chain and hostname.
Schema creation is not performed during ordinary runtime initialization.
Apply `migrations/postgres/0001_cloud_consent_grants.sql` with a dedicated
migration role, then connect using a separate least-privilege runtime role.
The constructor's `initialize_schema=True` option is reserved for disposable
integration tests and controlled bootstrap; production workers should leave it
false so their database identity does not need DDL privileges.
The optional `require_tls=False` constructor override exists for isolated
local tests or explicitly trusted local development only; production host
composition must not use it. Provision the CA trust bundle through the host
environment (for example, libpq's `sslrootcert`) and keep credentials in the
OS/deployment secret store rather than source control.

This adapter does not itself provide credentials, TLS certificate issuance,
backup, network isolation, identity resolution or host deployment composition.
