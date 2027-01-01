# Desktop automation capability contract

Status: architecture and security contract; implementation is not yet enabled.

Yuki should be able to help operate the user's desktop: launch approved applications, manage files, browse websites, and interact with visible UI controls. These capabilities must be real, observable and revocable—not simulated tool calls or unrestricted access to the host.

## Product capabilities

1. **Application launch** — launch an installed application by a registered application identifier or an explicitly selected executable. Show the resolved application, arguments, working directory and requested permissions before first use. Never accept a model-generated shell command as an application launch request.
2. **File management** — browse, search, preview, create, rename, move, copy and delete within user-selected roots. Use descriptor-relative/no-follow filesystem operations, reject symlinks and traversal, enforce file-count/size limits, and keep protected OS, credential, key, application and Yuki-private data outside ordinary workspace grants. Destructive or overwrite operations require exact-path and exact-content/target approval.
3. **Browser control** — open a visible browser session, navigate, inspect pages and interact with bounded elements. Browser content is untrusted input. Enforce HTTPS/public-destination checks, redirect and DNS-rebinding defenses, request-level egress policy, download quarantine, origin isolation and explicit confirmation for form submission, purchases, uploads, account changes or other consequential actions.
4. **Visible UI interaction** — locate controls using supported accessibility/UI Automation APIs and expose semantic actions (focus, activate, type, select, scroll) rather than unrestricted coordinate clicks. Screenshot/coordinate fallback, if later justified, must be separately permissioned, visible to the user, bounded to the active application/window and interruptible. Never bypass OS security prompts, MFA, CAPTCHA, consent dialogs or application access controls.

## Authorization and execution contract

- Derive the actor from the live authenticated desktop session. Never accept owner IDs or permission grants from model output or UI request JSON.
- Each action is a typed, schema-validated request with a unique request ID, deadline, cancellation token, target identity and minimal capability set.
- Read-only operations may use an explicit owner-configured grant. Side effects require a one-shot approval bound to a canonical digest of the exact application/window, operation, paths/URLs, arguments and expected state.
- Revalidate session, target identity, policy and approval immediately before the side effect. A changed target or changed digest invalidates approval.
- Persist an audit intent before execution and a result after execution. Audit failure blocks side effects. Record sanitized metadata, not secrets or page/file contents.
- Run OS interaction in a supervised, least-privilege worker. No arbitrary shell, Python evaluation, browser JavaScript injection or downloaded skill execution. Enforce process/resource/time bounds and hard cancellation where supported.
- Provide a global visible pause/stop control. Logout, revocation, shutdown, timeout or lost authorization must stop future actions and prevent stale results from being presented as successful.
- Never claim completion without a confirmed operating-system or application result. Ambiguous outcomes are reported as unknown and reconciled, not blindly replayed.

## Architecture

Keep `main.py` as the lightweight lazy dispatcher. Compose capabilities through modular services:

- `automation/desktop/`: typed action contracts, policy, approvals, audit, supervisor and platform adapters.
- `automation/filesystem/`: owner-selected roots and descriptor-relative operations.
- `automation/browser/`: isolated browser context and origin/request policy.
- `ui/desktop/`: permission previews, activity timeline, per-action approval, stop/pause and recovery UI.
- `tests/desktop_automation/`: contract, authorization, race, cancellation, path traversal, symlink, origin, redirect, download and platform integration tests.

Platform adapters should be capability-probed and fail closed. Start with Windows UI Automation and Linux AT-SPI; do not claim support for platforms or applications that have not passed integration tests. The current `automation/browser.py` is a read-only HTTPS allow-list page reader. `skills/file_skill.py` provides bounded metadata-only directory listing using a pinned workspace descriptor and no-follow traversal where supported; it fails closed where secure descriptor-relative access is unavailable. Neither is a general browser or file-management implementation.

## Delivery gates

1. Authenticated request and capability/permission model.
2. Safe read-only file listing/search and browser navigation, with UI-visible activity.
3. Preview-first file creation/rename/move/copy and bounded browser interactions.
4. Digest-bound approval for destructive file and consequential browser actions.
5. Platform-specific accessibility UI adapter with explicit target identity and stop control.
6. Signed/packaged Windows and Linux acceptance, adversarial tests, independent security review and recovery drills.

Do not expose a generic "click anywhere" or "control my whole computer" permission. Users can grant narrowly scoped app, folder and website access, and revoke it at any time. A user may explicitly authorize a particular action, but that does not turn untrusted page content or model output into authority.
