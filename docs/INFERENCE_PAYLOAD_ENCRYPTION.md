# Inference payload encryption

Yuki's production web launcher composes inference jobs through
`core.inference_runtime.build_inference_job_service`. That factory requires an
initialized OS credential store and always wraps the existing AES-GCM primitive
with `ChunkedInferencePayloadCipher`. It never creates replacement keys and
never falls back to plaintext when key custody is unavailable.

## First-time host setup

Run this once as the same OS user that will run Yuki:

```bash
python main.py security inference-keys initialize
python main.py security inference-keys status
python main.py web
```

The key commands report only non-secret key metadata. They do not print key
material. The provider uses the explicitly selected native credential store
(Windows Credential Locker, macOS Keychain, or Linux Secret Service). A Linux
host without an available Secret Service backend cannot start the encrypted
inference runtime.

## Storage contract

- Prompt and result bytes are encrypted before SQLite persistence.
- The existing AES-GCM implementation retains its 16 KB per-message limit.
  The inference envelope splits payloads into independently authenticated
  chunks and supports a maximum of 256,000 plaintext bytes.
- Associated data binds each chunk to the envelope version, job, owner, field,
  chunk count, total plaintext size and chunk index.
- Each chunk stores its own key identifier, so historical keys remain required
  after key rotation.
- Empty results are represented by an authenticated sentinel chunk.
- Missing keys, malformed envelopes, tampering and plaintext/ciphertext shadow
  state fail closed.
- Existing plaintext rows are migrated in a single SQLite write transaction
  when the encrypted service is first opened. An interrupted migration rolls
  back; reopening repeats the migration safely.

## Important boundary

Direct construction of `InferenceJobService` without a cipher remains available
for legacy tests and explicitly unencrypted development use. It is not a
production configuration. The production web launcher uses the strict factory.
Other runtime entrypoints must be audited and routed through that factory before
they can be considered protected. The reservation-aware inference lifecycle,
key backup/restore drills, key-loss recovery and complete desktop integration
remain separate release blockers.

Do not delete historical OS-keyring keys while any inference row references
them. Key retirement requires a verified re-encryption and backup/restore
procedure; the current provider intentionally retains historical keys.
