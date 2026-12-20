# Agent Skill resource-tree preview

`core/skill_resource_preview.py` provides a bounded, side-effect-free validation and preview step for a selected Agent Skill directory. It is not a GitHub client or installer.

## Contract

- The caller supplies Git tree entries obtained from a trusted transport and a full immutable commit SHA, and must explicitly assert `tree_complete=True` only when the Git Trees API response has `truncated=false` and the listing represents the complete repository tree at that commit.
- The user must select an explicit skill directory; only entries beneath that directory are included.
- A selected tree must contain `SKILL.md`.
- Truncated or unverified tree listings are rejected; callers must not turn a partial GitHub tree response into an installable preview.
- The preview records every supported regular resource by relative path, blob SHA, byte size and type.
- Symlinks, submodules, executable blobs, path traversal, case-colliding paths and special file types fail closed or are marked unsupported.
- Per-file, aggregate-byte, file-count, depth and listing-size bounds are enforced.
- Unsupported regular files are reported and make the preview non-installable. No script is run and no dependency is installed.
- The returned preview is metadata only; `execution_enabled` is always false.

## Limits

- 128 selected files
- 256 KiB per file
- 1 MiB aggregate selected file content
- 16 path components below the selected directory
- 10,000 entries in the supplied repository tree listing

## Integration boundary

The next installer stage must fetch blobs by their returned SHA from the exact pinned commit, verify each downloaded byte count and digest, stage into a fresh private temporary directory, re-check filesystem containment/reparse points while writing, and only publish after owner approval. Do not pass preview metadata directly into runtime execution authorization.

This module intentionally does not download GitHub content, write files, or update the external skill catalog. Repository acquisition, complete content verification, approval binding and CLI/desktop shared-registry integration remain separate work.
