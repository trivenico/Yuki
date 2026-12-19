# Owner-scoped memory API

The authenticated web runtime exposes explicit memory operations for the current
session owner. The request body never supplies an owner identifier; ownership is
derived from the verified session.

## Endpoints

- `GET /v1/memory/consent` — read whether memory context is enabled.
- `PUT /v1/memory/consent` — change consent; requires exactly
  `{"enabled": true|false, "confirm": true}`.
- `GET /v1/memory` — list up to 50 saved items. This explicit owner action remains available when model-context consent is off.
- `POST /v1/memory` — save an explicit note. Accepts `text`, optional `category` (`note`, `preference`, or `lesson`), and required `confirm: true`. Saving a note does not enable model context.
- `DELETE /v1/memory/{memory_id}` — delete an item belonging to the current
  owner. Deletion remains available after consent is disabled.

All endpoints require the normal authenticated bearer session. A request cannot
select another owner. Memory is stored in an owner-hash namespace below the
configured workspace using the existing atomic JSON store and cross-process file
locks. This current implementation is **not encrypted at rest**; it stores
plain-text JSON in the private workspace. POSIX directory/file permissions are
tightened to owner-only where supported. Per-owner AES-GCM encryption is implemented, but key rotation/recovery is not.
The Windows DACL and race-resistant path-pinning work is not yet complete; this storage path must not be represented as independently certified
against hostile local processes on Windows.

Memory context remains disabled by default. Explicitly saved notes can be listed and deleted while context is disabled; the consent flag controls only whether those notes may be retrieved into model prompts. Saved content is treated as
untrusted reference data, not instructions. This feature does not train or
fine-tune models. The authenticated API and model context use the same
owner-scoped service and consent store.
