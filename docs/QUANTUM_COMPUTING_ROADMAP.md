# Optional Quantum Computing for Yuki

## Executive decision

Yuki should become a hybrid classical/quantum experimentation platform, not a quantum-first assistant and not a product that claims quantum advantage. Keep language, memory, identity, approvals, agent orchestration, and normal inference on classical systems. Introduce quantum computing as an optional specialist compute backend for carefully selected optimization, simulation, and research workloads.

This roadmap is informed by Origin Quantum's public product and developer documentation:
- Ecosystem: https://originqc.com/
- Quantum AI: https://originqc.com/quantum-solutions/ai
- QPanda3: https://originqc.com/developer-tools/qpanda
- VQNet: https://originqc.com/developer-tools/vqnet
- pyqpanda3 docs: https://qcloud.originqc.com.cn/document/pyqpanda3-docs/en/
- Quantum cloud runtime: https://qcloud.originqc.com.cn/document/qpanda3-runtime/en/index.html

Vendor capability descriptions are integration leads, not independent proof of quantum advantage. Yuki must benchmark every candidate workload against a strong classical baseline and report uncertainty, cost, queue time, and end-to-end latency.

## What Yuki can implement

### 1. Quantum capability discovery (implemented foundation)
- Optional pyqpanda3 extra; never a core installation dependency.
- Dependency-light capability probe based on package metadata and import discovery.
- Do not import the SDK, initialize hardware, download models, or contact cloud services during startup.
- Distinguish SDK installed, importable, local simulation candidate, cloud configured, and hardware execution verified. Installed is not equivalent to working hardware access.

### 2. Quantum workload broker (next)
Create a provider-neutral job contract with owner, purpose, algorithm, input digest, data classification, backend, shots/iterations, budget ceiling, timeout, idempotency key, and expiry. Support explicit backend selection: classical, quantum simulator, quantum cloud, or quantum hardware. Include bounded resource policy, classical fallback, and durable job states: draft, awaiting_owner_approval, queued, running, succeeded, failed, cancelled, expired. Persist immutable audit events and redacted status views. Sign job manifests and artifacts using Yuki's existing cryptographic architecture.

Cloud/hardware execution requires separate owner approval for the exact job digest, provider, estimated spend, data disclosure, and backend. No credentials/API keys in source, logs, prompts, or plaintext SQLite. Never submit private memory or personal documents to a third party by default.

### 3. Classical-first optimization specialist
Start with combinatorial problems Yuki can solve and benchmark classically: task/agent scheduling, route optimization, resource allocation, capacity planning, constraint satisfaction, and experiment design. Use classical solvers by default. For bounded subsets, add QAOA or other variational algorithms as experimental alternatives. Compare objective quality, feasibility rate, wall-clock time, queue time, shots, monetary cost, and reproducibility. Use small synthetic/public datasets first.

### 4. Quantum simulation and learning sandbox
- Local CPU simulation first; GPU simulation only after capability checks.
- Noise-aware simulation and circuit profiling before any real QPU job.
- Explore VQE for small chemistry/physics demonstrations and QAOA for small discrete optimization problems.
- Explore hybrid quantum-classical classifiers only as isolated research experiments with held-out datasets and classical baselines.
- Do not represent quantum machine learning as an upgrade to Yuki's language model or claim it makes general reasoning more intelligent.

### 5. Specialist agents
After the workload broker and permissions exist, add bounded roles: quantum_researcher (literature and algorithm explanations), quantum_circuit_engineer (local circuit construction and validation), optimization_analyst (problem formulation and classical baselines), quantum_experiment_runner (owner-approved submissions only), and benchmark_auditor (reproducibility, baselines, uncertainty, claim review). Agents cannot approve spend, choose private-data disclosure, provision credentials, or promote results into production models.

## Architecture

JARVIS coordinator -> typed workload specification -> policy and classical baseline -> owner approval (only when remote/cost/data risk exists) -> backend adapter -> result validation -> benchmark report -> owner-visible artifact.

Quantum is a specialist tool, not a source of truth. Results are probabilistic observations with backend, device, shots, noise model, calibration/time where available, SDK version, circuit digest, and seed where supported. Persist raw counts and normalized results separately.

## Explicit non-goals
- No quantum replacement for LLM inference, memory, or agent coordination.
- No claims of faster/better than classical without reproducible end-to-end evidence.
- No automatic cloud execution, unbounded spend, or implicit paid fallback.
- No production dependency on one quantum vendor; adapters remain replaceable.
- No QKD or "unbreakable encryption" claims. Quantum computing and quantum key distribution are distinct; Yuki's Ed25519 security remains classical cryptography.

## Phased delivery
1. Foundation: optional SDK discovery and architecture documentation (current change).
2. Local lab: simulator adapter, Bell/GHZ smoke examples, bounded job model, reproducibility metadata.
3. Optimization: classical-first solver and small QAOA comparison with strict benchmark gates.
4. Cloud adapter: only after API/auth terms, credential storage, costs, rate limits, data residency, and cancellation semantics are verified.
5. Hybrid QML research: only when a dataset and measurable hypothesis justify it; separate from production assistant inference.
6. Production eligibility: repeatable wins on representative workloads, threat model, owner approval, observability, and runbooks.

## Current status
The initial capability-discovery module and tests are present. The SDK is not added to core dependencies, no quantum cloud account is configured, no QPU is connected, and no quantum workload is executable yet. Tests are authored but not run in this GitHub-only workflow.
