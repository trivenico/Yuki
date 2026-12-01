# Dedicated execution-gate image

This image is packaged and validated as a separate execution boundary on top of the durable worker-registry runtime.

The gate-first Docker command builder pins the initial container process to
`/usr/local/bin/yuki-execution-gate`. The general-purpose
`docker/Dockerfile` is intentionally unchanged: it remains the interactive
Yuki image with `python main.py` as its command.

## Build

Run from the repository root:

```sh
docker build \
  --file docker/Dockerfile.execution-gate \
  --tag yuki-execution-gate:dev .
```

The dedicated image installs the Yuki package without resolving the project's
optional/runtime dependency set, defaults to UID/GID 10001, and uses the generated
`yuki-execution-gate` console entrypoint. The runtime stage copies the
installed package and entrypoint only; it does not copy the source checkout or
build stage. The Dockerfile-specific ignore file excludes repository metadata,
development artifacts, local data, and environment files from the build
context.

At runtime, the gate-first command builder overrides the image's default user
with the non-root Yuki service UID/GID. This is intentional: the host-owned
authorization socket and its parent directory are private to that service
identity. The gate must have the same host-visible UID as the service to
traverse the bind-mounted directory and connect to the mode-0600 socket.

The image build workflow checks the configured image user and entrypoint,
confirms there is no default task command, and runs the entrypoint's argument
parser with `--help`.

## Runtime compatibility and security limitations

**Supported permission model is currently limited to rootful Docker without
user-namespace remapping**, with the gate process running as the same non-root
UID/GID as the Yuki host service. The socket directory is service-owned and
private, and the socket is mode 0600. This is the permission contract that
allows the gate to connect without exposing the authorization endpoint to
other host or container users.

Rootless Docker and Docker user-namespace remapping are **not yet supported
for execution-gate authorization delivery**. In those modes, the container's
UID may map to a different host UID, which cannot traverse the service-owned
0700 directory or access the service-owned 0600 socket. Do not loosen the
directory or socket to world-accessible permissions as a workaround. Support
requires an explicit, tested host-UID mapping and narrowly scoped directory
and socket ACL strategy, including cleanup and revocation.

A successful image build is **not** proof that the gate-first executor is safe
or production-enabled. This image work only packages the existing gate
receiver. The following remain separate acceptance requirements:

- verify the executable actually running in the container, not only its
  displayed `argv[0]`;
- test the supported rootful/no-userns permission contract against real Docker,
  including `SO_PEERCRED` UID/PID behavior and socket cleanup;
- separately design and validate rootless and user-namespace UID mapping before
  claiming compatibility with either mode;
- prove the host authorization session, Docker inspect evidence, one-shot
  release, exec transition, bounded monitoring, cancellation, and forced
  cleanup work together end to end;
- test daemon disconnect, interrupted create/start/exec, replay attempts,
  malformed authorization, timeout, and cleanup races on real Linux Docker;
- independently review the threat model and runtime isolation policy.

Do not enable generated-code execution or route existing worker traffic to
this image until those requirements have passing integration evidence.
