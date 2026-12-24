# Yuki First-Party Model Program

Yuki's long-term target is a model family owned and released by the Yuki project. This is a research and product direction, not a claim that Yuki currently owns or trains a foundation model. Production inference must remain model-independent and must not require a third-party account unless a separately authorized provider is selected.

## Product commitment

- Keep model artifacts, tokenizer, corpus manifests, training code, evaluations, checkpoints, and release metadata versioned independently.
- Treat Hugging Face and Kaggle as optional research, dataset, experimentation, or distribution sources—not runtime inference dependencies.
- Keep Oracle Cloud or another host as an optional deployment target, with hardware selected from measured model requirements and budget.
- Keep GitHub as the source of truth for code, configs, dataset manifests, evaluation definitions, and release metadata. Store large checkpoints in artifact storage with immutable hashes, not Git.

## Planned model family

| Model | Responsibility | Initial direction |
|---|---|---|
| Yuki-Core | General language and dialogue | Compact decoder-only transformer, only if training from scratch is justified |
| Yuki-Planner | Task decomposition and structured plans | Model-assisted planning with strict schema evaluations |
| Yuki-Embed | Local semantic representations | Separately evaluated compact embedding model |
| Yuki-Rank | Memory/document reranking | Compact relevance model |
| Yuki-Vision | Images and desktop-frame understanding | Later multimodal model with explicit capture controls |
| Yuki-Speech | Speech recognition and synthesis | Separate speech models and evaluations |

This is a roadmap, not a claim these models currently exist. Everyday conversation and task learning should first improve owner-controlled memory, retrieval, preference records, and evaluations; it must not silently update production foundation-model weights.

## Training and provenance policy

1. Record dataset source, owner, license, collection date, allowed purpose, filtering, deduplication, PII handling, and retention.
2. Do not train on data without compatible rights and licensing. Public availability does not mean unrestricted use.
3. A third-party base checkpoint cannot be relabeled as a first-party foundation model.
4. Track tokenizer, architecture, seeds, dataset snapshot hashes, code commit, framework versions, hardware, optimizer, scheduler, and checkpoint hashes.
5. Use held-out and adversarial evaluations; prevent test-set leakage.
6. Publish model cards with provenance, intended use, limitations, risks, and reproducibility evidence.
7. Sign release manifests and verify hashes before production loading.

## Runtime boundary

Production loads only explicitly installed local Yuki releases. It does not download weights on demand or silently switch to a third-party provider. If a Yuki model is missing, corrupt, or incompatible, model-dependent features report unavailable while deterministic local functions continue.

`core/model_registry.py` verifies manifest schema, declared first-party provenance policy, root-contained artifact paths, and SHA-256 hashes. It does not authenticate the manifest with a signature, load tensors, run inference, train weights, or verify model quality. Treat its digest checks as corruption/integrity checks relative to the manifest, not as proof of publisher identity.
