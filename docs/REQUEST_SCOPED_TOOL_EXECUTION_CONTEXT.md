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
even when nested. Existing ordinary one-argument tools retain their original
handler contract.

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
