# Docker runtime

The Dockerfile builds the image-owned execution-gate runtime used by the host-orchestrated gate-first sandbox path. Its configured entrypoint is `/usr/local/bin/yuki-execution-gate`; it is not the ordinary interactive Yuki CLI image. The image build installs the project package and verifies that the console executable exists.

A successful image build does **not** establish that a deployment is secure. The gate-first host executor must create containers with the reviewed fixed entrypoint, a digest-pinned image, a private gate-socket bind mount, restrictive capabilities and filesystem settings, and the required host-side identity and runtime-evidence checks. Do not start this image as an ad-hoc workload or override its entrypoint.

Do not mount the host home directory, Docker socket, SSH keys, cloud credentials, or other secrets into task containers. Use a dedicated disposable workspace, drop capabilities, use a read-only root filesystem where practical, and apply CPU, memory, process, and network limits in the host's container runtime. Do not expose Ollama or other host services to untrusted workloads.

The repository currently provides a CI image-build and entrypoint smoke check, not an automated image publisher or deployment pipeline. Production operators must publish and pin an immutable image digest through a separately controlled release process, and provision the host-owned release provenance records and signing keys. Docker inspect metadata is not cryptographic build attestation.
