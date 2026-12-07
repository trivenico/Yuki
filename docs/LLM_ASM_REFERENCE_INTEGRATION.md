# llm.asm Reference Assessment and Yuki Integration Plan

## Status

Assessment only. No llm.asm code, model weights, or bare-metal boot path has been imported into Yuki. The next implementation step is a benchmarked, opt-in local inference adapter; this document does not claim that adapter exists.

Reference repository: https://github.com/alesha-pro/llm.asm
Bare-metal project: https://github.com/alesha-pro/llm.asm/tree/main/02-baremetal-os
Reference article: https://www.hkepc.com/27384/

## What the reference demonstrates

The repository describes several distinct deliverables. The headline 24,252-byte artifact is a bootable Multiboot x86-64 kernel for a narrowly scoped Qwen3-0.6B chat appliance. It is not a 24 KB complete AI system:

- The model weights are approximately 614 MiB, with additional memory used for KV cache and scratch space.
- The kernel has a deliberately small hardware surface: CPU initialization and SIMD feature checks, memory mapping, SMP startup, VGA/serial/PS/2 input, timing, and ACPI poweroff.
- The project also provides a roughly 14.7 KB Linux-hosted inference executable. This is the more relevant starting point for Yuki because it does not require replacing the host OS.
- The author reports decode throughput gains on a specific AMD EPYC 7642 / Qwen3-0.6B Q8_0 setup. Treat those as author-reported results, not independently verified Yuki performance. The comparison is decode-focused; prompt prefill differs between implementations.
- The project requires x86-64 AVX2/FMA/F16C and is specialized for a small model and fixed hardware assumptions. It is not a portable general-purpose OS or a drop-in runtime for arbitrary Yuki models.

## Transferable engineering lessons

1. **Optimize the hot path, not the whole operating system.** The Linux-hosted assembly executable demonstrates that hand-tuned kernels can be evaluated without a bare-metal deployment.
2. **Keep inference separate from orchestration.** Model math, tokenization, and KV-cache management belong behind an inference boundary. Yuki should retain identity, memory, task state, permissions, approvals, audit, and recovery.
3. **Use explicit CPU feature detection and safe fallback.** AVX2/FMA/F16C code must never be dispatched on unsupported hardware. A portable backend remains available.
4. **Make memory ownership and limits explicit.** Model mapping, KV-cache sizing, context length, and concurrency need budgets and admission control. A small executable does not imply a small runtime memory footprint.
5. **Verify parity, not only tokens per second.** Compare token IDs and outputs against a trusted reference; measure prompt prefill, decode, first-token latency, peak RSS, and startup separately.
6. **Treat benchmark scope as part of the result.** Record CPU, OS, model/checkpoint hash, quantization, context, prompt length, generated tokens, thread count, warm/cold state, and repetitions. Compare equivalent workloads.

## Proposed Yuki integration

### Phase 0 — Reproducible evaluation

- Pin the upstream repository revision and license notice; do not vendor or execute moving main-branch artifacts.
- Build and run the Linux-hosted inference binary in a disposable, unprivileged environment.
- Use a small, explicitly downloaded model fixture and record its checksum and license separately.
- Benchmark against Yuki's current local provider on the same host, model, prompt set, context, and thread budget.
- Do not test the bare-metal kernel on a user's primary device. If pursued later, use disposable QEMU/KVM first and treat it as a separate appliance/OS project.

### Phase 1 — Optional backend adapter

If Phase 0 shows a meaningful, repeatable benefit, add a Yuki adapter behind the existing provider interface:

- Disabled by default; explicit configuration and an explicit model path.
- Launch only a pinned executable with fixed argv, controlled environment, no shell interpolation, bounded stdin/stdout, timeout, cancellation, and process cleanup.
- Enforce an allow-listed executable path and model path; reject symlinks or path changes where applicable, and verify expected hashes for packaged artifacts.
- Apply resource limits and concurrency admission; cap input bytes, context, generated tokens, and output bytes.
- Return normalized provider errors. Never expose raw provider stderr, credentials, or prompts in logs.
- Keep model output untrusted. It cannot grant tools, bypass approvals, or invoke hardware APIs.
- Preserve current local/cloud adapters and provider-independent Yuki workflows when this backend is absent or fails. No implicit cloud fallback.

### Phase 2 — Native kernel work only if justified

A bare-metal Yuki appliance is a separate product target, not an optimization switch for the desktop app. Before any implementation, require a target device/CPU, boot/update/recovery plan, signed artifact strategy, storage/network needs, threat model, and an explicit decision about losing host-OS services. Never give a model direct arbitrary hardware access.

## Acceptance gates

- Reproducible benchmark shows improvement on supported target hardware, including startup, first-token latency, prompt prefill, decode throughput, and peak memory.
- Token-level correctness and deterministic regression suite pass for supported inference cases.
- Unsupported CPU features fail closed or route to the configured portable backend.
- Cancellation, timeout, malformed output, oversized output, worker crash, and model-file replacement are tested.
- Security review confirms no shell injection, arbitrary executable selection, unrestricted file access, or privilege escalation.
- Feature remains opt-in until tests and benchmark evidence support enabling it.

## Recommendation

Start with the Linux-hosted inference executable as a research benchmark and potential optional provider. Do not import the bare-metal OS into Yuki's current application or promise a 24 KB Yuki runtime. The performance opportunity is the specialized inference hot path; the 24 KB figure describes the bootable kernel image, not the complete model/runtime footprint.
