# User interfaces

The canonical entry point is `python main.py`. It lazily dispatches to the guarded terminal, persistent chat, desktop, and loopback-only web/API surfaces.

The optional Textual supervision dashboard supports owner-scoped task inspection, explicit task approval, and proactive alert lifecycle review. Alert commands are:

- `/alerts` — list metadata for the authenticated owner.
- `/alert ack ALERT_ID VERSION ACKNOWLEDGE` — acknowledge one exact alert version.
- `/alert resolve ALERT_ID VERSION RESOLVE` — resolve one exact alert version.

Alert operations fail closed without an injected authorization callback. Lifecycle transitions require exact confirmation and optimistic version fencing. Listing omits alert message payloads. The dashboard does not start schedulers, workers, or notification transports; those remain host-owned capabilities and must be separately configured and authorized.

Future UI work must display exact action, target/workspace, risk, and one-time approval decisions; provide cancellation and audit views; and never bypass `core.permissions.PermissionGate`.
