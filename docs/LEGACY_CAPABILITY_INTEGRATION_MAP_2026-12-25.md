# Legacy capability integration map — 25 December 2026

**Reviewed main:** `cf1213679601b54796ac1a513f50eb087e47ca7f`  
**Purpose:** avoid duplicate or unsafe wholesale merges while recovering useful work from open historical PRs.

## Capability map

| Historical PR | Capability | Mainline evidence | Decision |
|---|---|---|---|
| #1583 | Approved specialist activation in local Brain | `core/local_brain_application_runtime.py` composes the hosted specialist runtime and passes its activation registry into `build_local_worker_runtime`; the worker receives the registry and remains inactive until a trusted manifest version is approved. | Core activation path is already integrated. Do not merge the PR wholesale. |
| #1578 | Provider health, shared specialist runtime and tool audit | Main contains `automation/provider_health.py`, `automation/specialist_tool_audit.py`, `automation/hosted_specialist_runtime.py`; local Brain composition shares provider and agent health stores. | Foundations are present. Audit any remaining desktop/provider-switch deltas individually. |
| #1595 | Consent-aware owner preference learning | Main contains `learning/preference_store.py`, owner-isolated `OwnerLearningService`, explicit consent checks, pairwise preference APIs, aggregate recommendations and task outcome reconciliation. | Do not duplicate the preference ledger. Review only branch deltas that are absent from main and preserve consent/erasure serialization. |
| #1611 | Request-bound authorization for classified cloud inference | Main provider layer exposes authorization-gateway hooks in `core/provider_application_runtime.py`, `providers/factory.py` and `providers/hybrid.py`. However, `core/local_brain_application_runtime.py` composes provider runtime without a trusted request-bound gateway context, and local specialist workers are explicitly configured with `allow_cloud=False`. The standard web launcher also creates its provider without cloud authorization dependencies. | Partial integration only. Keep cloud dispatch disabled until authenticated request principal, consent reference, policy revision, prompt/provider binding and audit decision are carried end-to-end for every cloud call. A task allowlist is not consent. |

## Important implementation boundaries

- The local Brain composition constructs a hosted specialist activation registry and shares its exact handler bindings with local workers. Catalog presence does not activate a specialist.
- Owner preference feedback is stored as bounded identifiers and aggregate counts; conversation prompts and responses are not accepted by the preference ledger. Local-learning consent and model-training consent remain separate.
- The provider hybrid adapter's compatibility `generate()` path is local-only. Classified cloud dispatch requires an `AuthorizationGateway`, authenticated `Principal`, one-shot consent reference and policy revision.
- `main.py` remains a lazy dispatcher. Runtime composition belongs in the application runtime and launcher modules.
- Do not transplant historical PRs with their branch ancestry. Reconcile individual files against current main and test lifecycle, authorization, cancellation, shutdown and erasure semantics.

## Remaining priorities

1. Complete the owner-authorized pre-claim inference reservation coordinator and cross-store crash recovery tracked by #576. Keep the inference API fail-closed until exact-generation reservation binding and fault-injection tests pass.
2. Complete the request-bound cloud authorization path across authenticated conversation requests and every provider switch. Keep cloud dispatch disabled until verified.
3. Continue production spawn-based specialist process isolation; current thread/fake adapters are not proof of OS process isolation.
4. Continue owner-erasure and OAuth lifecycle integration only with durable tombstones, cross-store recovery and account-isolation tests.
5. Run exact-head CI and supported OS/Python matrix before changing release gates.

## Verification limits

This is a source-level integration audit, not a test run. No local tests were executed. The previous mainline documentation commit is the reviewed parent; its push CI showed queued/pending jobs only. This document does not claim production readiness or a passing CI result.

No PR was created, merged, closed or retargeted. No side branch was changed or deleted.
