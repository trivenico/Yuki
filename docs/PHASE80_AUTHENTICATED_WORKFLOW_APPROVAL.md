# Phase 80 — authenticated workflow approval

## Invariant

A protected workflow can only receive durable approval through an application boundary that resolves the request into a trusted principal, checks the workflow approval permission, and optionally applies resource-level authorization. The store persists the approver and a SHA-256 hash of the authenticated session identifier alongside the exact request digest.

## Integration contract

- Inject a `principal_resolver(request_context)` that reads identity from the application's authenticated server-side session or verified identity middleware. Do not build the principal from request-body actor/session fields.
- Return an `AuthenticatedPrincipal` with a non-empty actor ID, session ID, and immutable permission set.
- Require the `workflow:approve` permission.
- Provide the optional resource authorizer when approvals depend on project membership, ownership, risk level, or environment.
- Any resolver or authorizer error fails closed.
- Keep direct `WorkflowRunStore.approve` access inside trusted server-side code only.

## Persistence and migration

The workflow store adds an additive `approved_session_hash` column. Existing approval records created before this field existed are not treated as valid for protected claims after migration. Session identifiers are hashed before persistence; raw session IDs are not stored.

## Active-session claim enforcement

`WorkflowRunStore(database_path, require_active_approval_sessions=True)` enables a fail-closed claim-time check for approval-gated queued work. The auth service and workflow store must point to the same SQLite database so the claim transaction can verify the exact approval-session token hash against `auth_sessions` and require that the row is unrevoked and unexpired. Account disablement also revokes the user's sessions, so outstanding approvals from those sessions become ineligible. A missing auth table fails closed. Non-approval work remains claimable without an approval session.

This check is performed in the same `BEGIN IMMEDIATE` transaction as task selection and the queued-to-running transition. It closes the gap where asynchronous logout cleanup fails or is delayed. It does not cancel work that was already claimed before session revocation; existing queued-task cancellation remains a separate cleanup operation. Deployments using separate auth and workflow databases must not enable this option until they provide an equivalent transactional session authority.

## Scope limits

This phase adds a reusable authenticated approval boundary; it does not claim a production HTTP route or identity provider is wired into Yuki's deployed application. The web/API integration must inject the actual authentication middleware. Session revocation, approval expiry, MFA/step-up authentication, and multi-approver policy remain follow-up controls for high-risk operations.

Run workflow-store and approval-service tests plus all required cross-platform quality gates on the exact PR head before merge.
## Composition audit — deployment gate

The current application composition does not construct a `WorkflowRunStore` from the `BuiltInAuthService` database path, nor does it enable `require_active_approval_sessions`. `build_conversation_runtime` receives the auth service and task runtime as separate injected dependencies; the existing API-runtime integration test deliberately uses `auth.sqlite` and `tasks.sqlite`. The dedicated worker service also delegates construction to an operator-supplied factory, so its database topology cannot be inferred from the generic entry point.

Consequently, claim-time active-session enforcement is implemented and regression-tested as an opt-in store capability, but it is **not established as active in the application's composed runtime**. Do not describe approval-session revocation as enforced end-to-end in a deployment that has not verified this wiring.

Before enabling it in a deployment, the trusted composition factory must either:
1. construct auth and workflow services over the same protected SQLite database and set `require_active_approval_sessions=True`; or
2. provide a separately reviewed transactional session-authority design that gives the claim transaction an equally strong revocation/expiry fence.

The factory must fail startup if it cannot prove the selected topology and enforcement mode. Add a composition-level integration test that revokes/expires an approval session and proves the worker cannot claim the queued task. Separate-database deployments must remain explicitly unsupported for this guarantee until option 2 exists.
## Trusted task-runtime composition helper

`automation.authenticated_task_runtime.build_authenticated_task_runtime(auth_service, authorize=...)` is the supported composition primitive for a worker host that uses built-in authentication. It creates `WorkflowRunStore` using the exact `auth_service.database_path`, always enables `require_active_approval_sessions=True`, and returns a `TaskRuntime` with the caller's explicit task authorizer. It rejects a missing/invalid auth service or authorizer; callers cannot pass a second workflow database path or disable strict claim fencing.

Use this helper inside the operator-trusted `YUKI_WORKER_SUPERVISOR_FACTORY` implementation, then pass the returned runtime to the coordinator, workers, and recovery callback. The helper does not start a worker, choose service-actor permissions, construct a supervisor, or configure the API process. The host must still provide least-privilege authorization and prove that every worker/recovery component shares this exact `TaskRuntime`.

The composition helper now has a regression test that approves a protected task, revokes the approving session, and verifies the queued task remains unclaimable. This is a composition-level unit/integration boundary for the shared SQLite runtime; it does not prove that a particular deployment's operator factory actually calls the helper. Deployment verification must inspect that factory and exercise its real worker startup path.