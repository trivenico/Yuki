# Request-scoped trusted tool execution context

Protected tools need the live authenticated session at the moment of execution.
A user ID captured when the tool registry is created is not sufficient evidence
that the session is still valid.

The conversation API creates an immutable `ToolExecutionContext` after
`BuiltInAuthService.resolve_session()` succeeds. It carries the authenticated
actor ID, the live bearer token, and the chat request ID through:

`YukiConversationAPI -> ConversationService -> AgentExecutionLoop -> StructuredToolProtocol -> GuardedToolRuntime`

The context is passed as a separate Python argument. It is not part of the
model tool-call envelope, JSON arguments, tool schema, prompt, conversation
history, result formatting, or audit telemetry. Its token field is excluded
from the dataclass representation. Do not serialize the context (including
with dataclass helpers), persist it, or log it.

## Registering a protected handler

A protected handler is an explicitly context-aware callable object:

```python
class PublishedKnowledgeSearch:
    def __call__(self, argument: str) -> str:
        raise RuntimeError("context-aware invocation is required")

    def invoke_with_context(self, argument: str, context: ToolExecutionContext) -> str:
        # Parse only user search terms from argument.
        # Select workspace/source scope from trusted application state,
        # not from model-supplied workspace_id or source_id fields.
        # Call FreshWorkspaceAuthorizer.authorize() with context.session_token
        # immediately before each protected read, and revalidate the source.
        ...
```

Register its name in `GuardedToolRuntime(context_required_tools={...})`.
Construction fails if a required tool is missing or does not implement
`invoke_with_context`. Dispatch without a trusted context is denied. Protected
arguments are also rejected if they contain identity/scope selectors such as
`session_token`, `actor_id`, `workspace_id`, `source_id`, or `request_id`,
even when nested. Every registered tool is context-required by default. Ordinary one-argument
handlers remain supported only when their names are explicitly placed in the
reviewed `legacy_tools={...}` allowlist. The context-required and legacy sets
must be disjoint and together cover the complete registry; omitted or
misclassified tools make construction fail. Keep this allowlist small and
exclude tools that read user data, credentials, workspace files, or remote state.

The context is not itself an authorization decision. A protected handler must
resolve the live session using `context.session_token`, require the resolved
principal to match `context.actor_id`, and re-check current membership/grant/
policy at the operation boundary. It must fail closed if authorization or
durable audit is unavailable.
The context intentionally does not contain a workspace or source identifier:
those must come from trusted application selection and policy, never from the
model's arguments.

Both streaming and non-streaming chat routes pass the same request-scoped
context. Direct/internal callers may omit it for backwards compatibility, but
context-required tools remain unavailable to those calls.


## Live-session handler wrapper

`SessionBoundToolHandler(auth_service, reader)` provides the common session
and actor fence for protected readers. It resolves the live session and checks
that its user ID matches `context.actor_id` before invoking the reader, then
resolves the session again before returning the reader result. If the session
was revoked or the account disabled during the read, the result is discarded.
The reader remains responsible for resource-level authorization, workspace
membership, source freshness, and any operation-specific policy checks.


## Authorization freshness during a read

The built-in auth service exposes a monotonic `authorization_version` on
each `AuthenticatedUser`. Existing databases are upgraded in place with a
version initialized to 1. A SQLite trigger increments the version whenever
the account role or disabled state changes. Since the built-in permission
set is derived from role, this also fences permission changes represented by
a role update. Do not reset or reuse a version.

`SessionBoundToolHandler` snapshots this version before calling the reader
and requires the same version when resolving the session again before
releasing content. This catches a role change even if the role is changed
back before the read finishes. A missing or malformed version fails closed.

This account-level version does not represent workspace membership, source
grants, or other external resource policy. The protected reader must still
revalidate those permissions against their authoritative store immediately
before returning protected content, ideally using a monotonic revision or
authorization receipt bound to actor, resource, and scope.

## Integration status in the shared application runtime

The context carrier and out-of-band propagation are integrated through the authenticated conversation API, conversation service, bounded agent loop, structured tool protocol, and guarded tool runtime.

The local CLI conversation composition continues to use deny-all tools and does not manufacture an authenticated network session. Context-aware tool handlers must still re-resolve the session and current resource/workspace grants at the operation boundary. Possessing a `ToolExecutionContext` is not, by itself, authorization to access a resource.

Knowledge Core's database-backed workspace authorizer, source verifier, generation repository, and retrieval adapter are separate integration steps. They are not enabled by this change.
