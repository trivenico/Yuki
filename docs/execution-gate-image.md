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
optional/runtime dependency set, runs as UID/GID 10001, and uses the generated
`yuki-execution-gate` console entrypoint. The runtime stage copies the
installed package and entrypoint only; it does not copy the source checkout or
build stage. The Dockerfile-specific ignore file excludes repository metadata,
development artifacts, local data, and environment files from the build
context.

The image build workflow checks the configured user and entrypoint, confirms
there is no default task command, and runs the entrypoint's argument parser
with `--help`.

## Important limitations

A successful image build is **not** proof that the gate-first executor is safe
or production-enabled. This image work only packages the existing gate
receiver. The following remain separate acceptance requirements:

- verify the executable actually running in the container, not only its
  displayed `argv[0]`;
- validate the mounted host Unix socket and `SO_PEERCRED` UID/PID behavior
  with rootful, rootless, and user-namespace Docker configurations;
- prove the host authorization session, Docker inspect evidence, one-shot
  release, exec transition, bounded monitoring, cancellation, and forced
  cleanup work together end to end;
- test daemon disconnect, interrupted create/start/exec, replay attempts,
  malformed authorization, timeout, and cleanup races on real Linux Docker;
- independently review the threat model and runtime isolation policy.

Do not enable generated-code execution or route existing worker traffic to
this image until those requirements have passing integration evidence.
