# GitHub HTTPS JSON transport

`core/github_https_transport.py` provides the default transport boundary for the pinned Agent Skill acquisition client.

- Uses the platform TLS trust store and an HTTPS-only `api.github.com` origin allowlist.
- Rejects URL user-info, nonstandard ports, arbitrary query strings and fragments.
- Rejects redirects rather than following a potentially changed destination.
- Uses bounded timeouts and a configurable response-body cap (1 KiB–8 MiB).
- Parses UTF-8 JSON objects only.
- Supports an optional bearer token supplied by the host; token characters are validated and the token is never put in a URL or exception text.

The host remains responsible for retrieving tokens from an OS credential vault, handling user consent for private repositories, and choosing an operational rate-limit policy. This transport does not log request headers or response bodies.

The injected transport can be passed to `GitHubSkillSource`; the two components remain separately testable. Tests use a fake opener and make no network requests.
