# Paired device heartbeat client

Yuki's paired-device client reports bounded hardware capability metadata and sends
authenticated heartbeat updates. It does not execute remote commands, download
models, or accept workload dispatch.

## Endpoint and credential handling

- Use HTTPS for all non-loopback endpoints.
- HTTP is accepted only for localhost, 127.0.0.1 and ::1 development.
- URL user-info, query strings and fragments are rejected.
- Every redirect (301, 302, 303, 307 or 308), including same-origin redirects,
  is rejected. The production opener does not follow redirects.
- The bearer credential is supplied through YUKI_DEVICE_TOKEN; do not put it
  in command-line arguments, URLs, logs or configuration committed to source.
- Configure YUKI_DEVICE_ENDPOINT with the API origin and optional base path.
- The default sequence file is ~/.yuki/device-sequence; override it with
  YUKI_DEVICE_SEQUENCE_FILE.

## Sequence durability and concurrent processes

Sequence allocation is serialized with an OS advisory lock shared by processes
on Windows, macOS and Linux. The client writes through a unique temporary file
in the same directory, flushes and fsyncs the file, atomically replaces the
state file, and fsyncs the containing directory on POSIX systems. The state,
lock and temporary files use restrictive permissions where supported.

Multiple Yuki processes may share a sequence path and credential; allocation is
serialized. If the sequence state becomes unreadable, is missing after initial
lock creation, or is not a regular file, the client fails closed rather than
resetting its local sequence. An interrupted first-ever initialization can
therefore require operator repair; it is never silently reset. Back up the
sequence state together with device enrollment records. Server-side monotonic
sequence enforcement remains authoritative.

The cross-platform CI matrix covers Windows, macOS and Linux on Python 3.10–3.12,
including concurrent process allocation and redirect rejection. Local HTTP
redirect tests use loopback only.

## Enrollment and secret storage

The owner creates a short-lived pairing challenge from an authenticated Yuki
session. Display the code only to the intended owner and submit it from the new
device over HTTPS. The API returns the device bearer token once; it cannot be
retrieved later. Revoke and re-pair a device if the token is lost. Never include
the pairing code or token in support bundles, telemetry, shell history, crash
reports or application logs.

Store the token in the operating system's credential store where available:

- Windows: Windows Credential Manager / DPAPI-backed user credentials.
- Linux desktop: Secret Service (for example, GNOME Keyring or KWallet).
- macOS clients: Keychain.
- Headless Linux: prefer a dedicated secret manager. If an operator-managed
  file is unavoidable, keep it outside the workspace, owned by the service
  account, mode 0600, on an encrypted filesystem, and never copy it into backups
  without equivalent encryption and access controls.

YUKI_DEVICE_TOKEN is a compatibility input for launching the client, not a
recommended long-term storage mechanism. Inject it from the OS credential
store or service secret manager at process start; do not persist it in a
plaintext .env, desktop settings file, command-line argument or unit file.

## Pairing abuse limits and reverse proxies

Challenge creation is limited to 10 attempts per owner in a five-minute window;
pairing submissions are limited to 10 attempts per client address in the same
window. Counters are stored as identity digests in the pairing SQLite database
and survive process restarts. The table is bounded; when it reaches capacity,
new identities fail closed rather than evicting active buckets and resetting
other clients' limits.

The API uses the ASGI connection peer address (scope client) for pairing
attempt limits. Do not derive this identity from an arbitrary
X-Forwarded-For header. If deployed behind a reverse proxy, configure the ASGI
server/proxy integration to accept forwarded client addresses only from
explicitly trusted proxy hops, and verify that untrusted clients cannot spoof
the resulting ASGI client address. Otherwise clients may share the proxy's
address bucket and be rate-limited together.

The SQLite limiter coordinates processes that share the same database file; it
is not a distributed limiter across independent hosts with separate databases.
Multi-host deployments must add an edge/WAF limit and a shared transactional
rate-limit authority before claiming a global per-client limit. Keep the API
limit enabled as a second layer.
