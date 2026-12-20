# Agent Skill pinned-resource verification

`core/skill_resource_verification.py` adds a verification step after resource-tree preview and before any future installation.

## Verification contract

- Accepts only a `SkillTreePreview` and an exact path-to-bytes mapping.
- Requires the supplied path set to match every supported preview resource exactly; missing and extra resources are rejected.
- Checks every byte length against the preview.
- Recomputes the Git blob object ID, including the Git `blob <length>\0` header, using SHA-1 or SHA-256 according to the immutable commit ID format.
- Parses `SKILL.md` only after its bytes and blob ID have been verified.
- Returns immutable verified-resource records. It does not persist files or grant execution approval.

## Required caller guarantees

The caller must fetch the Git tree and blobs from the exact immutable commit represented by the preview, not from a branch name or a later default-branch snapshot. The verifier binds downloaded bytes to the tree's blob IDs; it cannot independently prove that an untrusted caller obtained the preview from GitHub or that a transport returned the correct commit tree.

## Still not implemented

No network acquisition, installation, registry mutation, owner approval, update/remove workflow, or runtime activation is performed. Those require a separate owner-authorized installation transaction with private staging, filesystem containment and reparse-point checks, durable provenance, rollback, and CLI/desktop integration.
