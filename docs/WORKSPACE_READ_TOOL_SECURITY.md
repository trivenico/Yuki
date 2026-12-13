# Workspace read-tool security boundary

Yuki's `automation.authorized_read_tools.AuthorizedReadOnlyTools` is a permission-checked, read-only workspace inspection primitive. It is deliberately not registered as an executable capability by the default local conversation runtime.

## Filesystem boundary

- The workspace root is pinned with a directory descriptor when the platform exposes the required `dir_fd`, `O_NOFOLLOW`, descriptor-based `scandir`, and no-follow `stat` support.
- Each directory/file component is opened relative to the pinned descriptor. Symlinks are not followed; opened file types and link counts are checked with descriptor metadata.
- Listing and search enforce per-directory, total-entry, file-count, depth, result-count, and actual-byte budgets.
- Workspace arguments must be exact bounded JSON values. Non-finite numbers, tuples, custom objects, excessive nesting, and unsupported values are rejected.
- Platforms without the required descriptor-relative primitives fail closed instead of falling back to path-based access.
- The adapter exposes `close()`; any future host composition must close it during deterministic runtime shutdown.

## Trust and activation

The adapter still requires a trusted `ToolPrincipal`, a live host-supplied principal trust callback, explicit permissions, and a durable audit callback. Workspace contents remain untrusted model input.

The capability is not yet composed into `LocalBrainApplicationRuntime`, the authenticated web runtime, or the default chat protocol. A manifest-authorized gateway and its activation/audit dependencies must be composed before exposing these tools to specialists. Do not advertise tool schemas without registering the matching guarded handler in the same request-scoped protocol.

## Strict durable JSON

`core.agent_results.validate_agent_result` now provides bounded, detached, exact-built-in JSON validation. `WorkflowRunStore` applies it when persisting workflow definitions/results/event payloads and uses duplicate-key/non-finite rejecting parsing when reading persisted records. This protects durable workflow state from ambiguous or corrupted JSON.

## Validation

Regression tests cover symlink-swap races, hard-linked files, strict JSON argument types, bounded directory enumeration, unsupported platform behavior, malformed persisted workflow definitions/results/events, and existing task lifecycle contracts. They are committed but must pass the full cross-platform CI matrix before these capabilities can be enabled.