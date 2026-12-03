# Ternary local inference for Yuki

Status: initial opt-in provider adapter and unit tests implemented; no model is downloaded and no inference server is started automatically.

## Decision

Support Ternary Bonsai as an optional, operator-selected local inference backend. Keep Yuki's planner, task journal, tenant ownership, approvals, TaskHarness, Toolbox, invocation fencing, and independent evaluator as the authority for agent behavior.

Ternary quantization applies to neural-network weights, not to Yuki's Python code, task records, SQLite journals, tool schemas, or policy. Yuki should consume a compatible quantized model through an inference runtime; it should not implement its own weight quantizer or alter model weights.

## What the reviewed sources establish

- PrismML's Bonsai demo documents Ternary-Bonsai GGUF and MLX formats, OpenAI-compatible native tool calls, MCP integration, vision support on 27B, reasoning budgets, and multiple model sizes.
- The demo describes ternary weights as values in {-s, 0, +s}, packed in a 2-bit representation. The effective model footprint is approximately 1.7 bits per weight, not exactly 1 bit.
- The demo documents current GGUF format/backend compatibility differences. Its group-64 Q2_0 files are the mainline llama.cpp-compatible variant; group-128 Q2_0 files are for the Prism fork. Runtime/model-format compatibility must be pinned and tested, not guessed.
- PrismML's November 24, 2026 announcement reports a 5.9 GB pack for Ternary Bonsai 2.5 27B and publishes vendor benchmark results. Treat those numbers as vendor-reported, not Yuki acceptance results.
- The demo's memory table estimates approximately 7.8 GiB for 27B at 4K context on llama.cpp, before additional Yuki process/tooling overhead. The 27B model is therefore not viable on Yuki's 512 MiB Micro profile.
- The separate OrcaRouter repository applies runtime refusal-direction ablation to the model. That is a behavioral intervention, not ternary quantization. Yuki must not adopt its refusal-removal behavior or weaken Yuki's trusted safety and authorization policies.

## Proposed Yuki integration

1. Implemented initial opt-in adapter: `providers/llama_cpp.py` speaks OpenAI Chat Completions to a separately managed llama.cpp server. It accepts only literal loopback IPs (127.0.0.1 or ::1) over HTTP; rejects DNS hostnames, remote HTTP, credentials, query/fragment/path overrides, and redirects. The cloud provider HTTPS allowlist is unchanged. This deliberately stricter policy avoids DNS resolution ambiguity.
2. Reuse the existing ProviderAgentAdapter and AgentExecutionLoop contract. The model may propose calls only; Yuki's TaskToolboxSession, GuardedToolRuntime, task lease/cancellation guard, and MCP policy remain responsible for actual execution.
3. Require an operator-selected model path/name and pinned runtime/model format. Never download weights, launch a server, expose a listener, or connect an MCP server automatically during task execution.
4. Route local inference by resource profile and measured available memory. A 512 MiB Micro profile remains model-free; 27B is an optional higher-memory tier. Smaller 1.7B/4B/8B models require their own measured memory and quality gates.
5. Keep external MCP servers per-task opt-in. Filter schemas through Yuki's task harness before sending them to the model. Avoid attaching a large global tool catalog to every prompt.
6. Bound context, reasoning tokens, output tokens, wall time, parallel requests, and KV cache. Do not advertise a 256K context merely because the model supports it; calculate the effective budget from runtime memory.
7. Add a local inference health check that reports runtime/model identity and readiness without logging prompts, credentials, or private task data.

## Implementation status

- The dedicated provider adapter and provider-factory selection (`provider: llama_cpp`) are implemented on the existing low-resource PR branch. Model name and endpoint are explicit (`YUKI_LLAMA_CPP_MODEL`, `YUKI_LLAMA_CPP_BASE_URL`, or configuration); the default endpoint is loopback `127.0.0.1:8080`. No model download or server startup is performed.
- The factory blocks llama.cpp on Micro and unknown resource profiles before provider construction.
- Chat responses are normalized into tool-call proposals and restricted to tool names supplied by the task. The adapter does not execute tools; Toolbox, guarded runtime, task lease/cancellation fencing, and MCP policy remain authoritative.
- Unit tests cover loopback URL restrictions (including zero ports), resource-profile blocking, explicit model configuration, valid tool proposals, rejection of unadvertised tool names, HTTP redirect rejection, response-size limits, request timeout enforcement, strict rejection of non-standard JSON constants, malformed tool-call envelope rejection, strict-flag type validation, and a two-turn ProviderAgentAdapter → AgentExecutionLoop → GuardedToolRuntime round trip. These tests are committed but have not yet been confirmed by CI.
- Remaining before enablement: pinned llama.cpp/model integration test, runtime/model hash reporting, memory/latency benchmarks, and end-to-end task-toolbox lease-fencing validation.

## Acceptance gates

- Unit tests: loopback-only URL validation, redirect rejection, no cloud credentials, malformed tool-call rejection, tool-name allowlisting, oversized responses, timeout, and unavailable server.
- Integration tests against a pinned llama.cpp build and a small compatible test model; verify OpenAI tool_calls round-trips through ProviderAgentAdapter and AgentExecutionLoop.
- Security tests prove the model cannot call tools outside the task harness, cannot bypass lease fencing, and cannot approve tasks or alter tenant/policy state.
- Benchmark Yuki task success, evaluator acceptance, tool-call correctness, retry rate, latency, peak RSS/VRAM, and energy where measurable. Compare a full-precision or stronger reference, Bonsai ternary, and smaller local baselines on the same task set.
- Pin model repository revision, artifact hashes, runtime version, model format, chat template, and license/provenance metadata.

## Licensing and provenance

The Bonsai demo source repository declares Apache-2.0. PrismML's announcement states that Bonsai 2.5 weights are available under Apache 2.0. Verify the exact license and model-card terms for each downloaded weight artifact and retain notices. Do not copy the separate OrcaRouter ablation code or refusal-direction assets into Yuki without a separate provenance and safety review.

## Rollout

Keep this feature opt-in and behind an explicit provider setting. First land the adapter and deterministic tests in an existing provider/runtime PR, then run the pinned local integration suite, then expose it in the provider catalog and setup documentation. Do not couple this work to the tenant plan/coordinator dependency PR.