# Yuki model artifact and training program

## Purpose

Yuki uses a provider-independent application runtime and can optionally use local models. This document separates three different capabilities:

1. Provider-backed inference using a locally or remotely configured provider.
2. Verified installation of a model artifact with known provenance and hashes.
3. Training and promotion of a Yuki-owned model.

Only the first capability is part of the existing usable provider path. The artifact registry added in this integration branch implements metadata and byte-integrity verification. It does not load tensors, run inference, download weights, train models or activate releases.

## Model artifact contract

`core.model_registry.ModelRegistry` accepts version-1 JSON manifests with:

- Stable model ID and semantic version.
- Model family and trusted architecture identifier.
- Origin: random initialization, a Yuki checkpoint, a third-party checkpoint, or a Yuki fine-tune.
- License and training-data provenance summaries.
- Bounded unique task identifiers.
- Exactly three artifact roles: weights, tokenizer and config.
- SHA-256 for every artifact.
- Required lineage for third-party and fine-tuned weights: upstream repository, immutable revision, upstream license, HTTPS source URL and bounded modification history.

Third-party lineage is traceability metadata, not legal approval. A manifest marked verified means only that its schema, path policy, provenance fields and artifact hashes passed local checks. It does not establish ownership, license compatibility, safety, model quality or inference compatibility.

The registry rejects traversal, absolute paths, symlinks, Windows reparse points, hard-linked files, duplicate JSON keys, unknown fields, oversized artifacts and digest mismatches. It uses the existing pinned no-follow file reader for each artifact. Parent-directory path checks remain path-based; they are not a hostile-concurrent-filesystem handle-relative guarantee. Keep the registry under a private owner-controlled data root.

## Reuse and licensing

Yuki may reuse mature open-source code, tokenizers, datasets and model checkpoints only after reviewing the exact revision and each asset's license and permitted use. Code, weights, tokenizer, configuration, training data and evaluation data may have different terms. Preserve attribution and required notices. Public availability is not proof of training or redistribution rights. Quarantine unclear assets.

Prefer non-executable tensor formats such as Safetensors. Do not load untrusted pickle checkpoints or run repository-provided installation scripts during artifact intake.

## Training direction

The practical path is to start with an existing compatible open-weight model when its license permits, then evaluate parameter-efficient fine-tuning such as LoRA/QLoRA on explicitly consented and licensed data. Training from random initialization is a separate research program requiring substantial data, compute and evaluation; it is not a shortcut to a capable assistant.

The existing consent-gated dataset validator and experience ledger are foundations only. A production training system still needs:
- Owner-approved dataset export with deletion and provenance.
- Secret/PII screening, rights review, deduplication and leakage-group splits.
- Resource preflight and cancellable training jobs.
- Reproducible training manifests and immutable checkpoints.
- Held-out quality, safety, tool-use, latency and resource evaluations.
- Candidate registry with independent review, explicit approval and rollback.
- Separate local and OCI artifact storage policies.

No user conversations are silently collected for training. Model-training consent is independent from local-learning consent and defaults off.

## Hardware and deployment

Local inference can avoid per-token provider fees but still requires compatible hardware, model storage, electricity and license compliance. OCI GPU availability, quotas and cost must be confirmed in the target tenancy before provisioning. The model registry is local-file based and is not a multi-node artifact service.

## Current boundary

The registry does not activate models and is not connected to the provider selector. The existing Ollama/provider adapters remain the supported inference route. Do not describe the tiny byte-level model experiments from historical PR #797 as a production Yuki assistant; those experiments were explicitly training/runtime prototypes and are not being enabled in the application.

## Verify an installed manifest

Place a release directory under the configured workspace's `models` folder, preserving the relative paths declared by its manifest. Then run:

```bash
yuki model-verify yuki-core.json
```

The command validates metadata and artifact hashes without initializing a provider, loading tensor weights, downloading files or activating a model. A successful result is an integrity check only; it is not a quality, safety, license or inference acceptance decision.
