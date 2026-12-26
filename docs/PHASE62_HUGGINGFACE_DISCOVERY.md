# Phase 62 — Hugging Face model discovery

This document is the original Phase 62 discovery-policy note. The more complete
operational interface, supported task list, output schema, and test coverage are
documented in [PHASE62_HUGGINGFACE_MODEL_DISCOVERY.md](PHASE62_HUGGINGFACE_MODEL_DISCOVERY.md).
Both files describe the same Phase 62 capability; they are complementary records,
not separate phase deliveries.

## Canonical implementation

- Discovery client: `providers.huggingface_discovery.HuggingFaceDiscovery`
- CLI entry point: `yuki_model_discovery.py`
- Regression tests: `tests/test_huggingface_discovery.py`

Run discovery with:

```bash
python yuki_model_discovery.py --task text-generation --sort downloads --limit 10
```

The client queries public Hugging Face Hub model metadata only. It does not
download model weights, install dependencies, execute repository code, or change
the active provider. Results require human review of the model card, license,
security posture, hardware requirements, context window, and task-specific
evaluation before use.

Discovery results are not endorsements or benchmark scores. Missing license
metadata is a review blocker; gated models require separate access review.
Optional credentials are read from `HF_TOKEN` and sent only to the official
Hugging Face Hub API endpoint. Never put tokens in command-line arguments,
source code, YAML, or committed files.

See the companion document for request bounds, output fields, review flags,
security limitations, and mocked test coverage.
