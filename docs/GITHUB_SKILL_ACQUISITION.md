# Pinned GitHub Agent Skill acquisition

`core/github_skill_source.py` adds a transport-injected, read-only acquisition boundary for external Agent Skills.

## Contract

- Accepts only an `owner/repository` identifier and a full immutable 40-character SHA-1 or 64-character SHA-256 commit ID.
- Fetches the commit object and requires its returned identity to equal the requested commit.
- Fetches the recursive Git tree by the commit's tree object ID, checks the returned tree identity, and rejects missing or true `truncated` status. Only an explicit JSON boolean `false` permits a complete-tree preview.
- Delegates path, resource count, size, depth, case-collision, symlink, submodule and supported-file checks to `preview_skill_tree`.
- Fetches each supported blob by its exact tree SHA, requires base64 encoding, checks response size, and then verifies Git blob object IDs and manifest validity.
- Returns preview metadata and verified in-memory bytes. It does not persist, install, approve, import, or execute content.

## Transport responsibility

By default, `GitHubSkillSource` uses `GitHubHTTPSJSONTransport`. Hosts may inject `request_json(url)` to provide OS-vault credentials, proxy policy, or deterministic tests. The transport must use HTTPS with certificate validation, bounded connect/read timeouts, redirect rejection and bounded response bodies. It receives only fixed `api.github.com` URLs created by the module. Any GitHub token must be held by that transport, never included in a URL or error string.

The default transport uses the platform TLS trust store, rejects redirects and non-GitHub URLs, enforces a bounded timeout and response size, and does not expose response bodies in errors. Private-repository credentials must still be supplied by the host from an OS credential vault. A transport exception is converted to a stable error code without exposing its message.

## Remaining installation gates

This is acquisition and verification only. Before installation, Yuki still needs owner approval bound to the exact repository, commit, selected path and content digest; private same-filesystem staging; atomic publication; rollback and revoke; and a single shared CLI/desktop registry. No scripts or dependencies are installed or executed.
