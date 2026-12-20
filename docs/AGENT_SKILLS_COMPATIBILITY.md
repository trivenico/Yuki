# Agent Skills compatibility in Yuki

**Status:** partial compatibility; not a claim of full Agent Skills, Claude Code, or third-party skill ecosystem compatibility.

This document describes the implementation on the integration branch. It is intentionally conservative: imported instructions and metadata are untrusted input, not trusted policy or executable plugins.

## Supported today

- Parse a single `SKILL.md` document with YAML frontmatter using a safe loader.
- Require a bounded UTF-8 document (64 KiB maximum) and bounded frontmatter (16 KiB maximum).
- Reject duplicate YAML keys, YAML anchors/aliases, non-mapping frontmatter, unsupported frontmatter keys, empty instruction bodies, and invalid metadata shapes.
- Preserve bounded metadata fields including `license`, `author`, `version`, `compatibility`, and a bounded custom `metadata` mapping.
- Treat imported Markdown as high-risk by default; third-party metadata cannot lower its risk.
- Parse bounded JSON skill packs with duplicate-key rejection.
- Stage a single source file in an external metadata catalog with repository/path/immutable-commit provenance and a SHA-256 content digest.
- Keep staged external entries quarantined until explicit security and license review. Record review, enable, disable, and revoke transitions with a bounded audit history.
- Provide CLI inspection and lifecycle commands under `yuki skills`; external catalog operations explicitly report that they do not enable execution.
- Remove locally installed JSON skill packs through the existing `remove_skill_pack` helper.

## Explicitly not supported yet

- Fetching a remote GitHub repository or selecting a skill directory from a multi-skill repository.
- Pinning and verifying a remote repository commit as part of a complete acquisition workflow.
- Previewing every file in a selected skill directory before approval.
- Installing sibling resources, templates, referenced Markdown, or bounded data files from a skill directory.
- Detecting all script/runtime dependencies across a repository and producing a complete compatibility report.
- A unified installed-skill registry shared by the CLI and desktop UI.
- Complete list/inspect/update/remove lifecycle for installed third-party skills in both CLI and desktop.
- Automatic dependency installation, script execution, or shell/tool activation.

The external catalog's `enabled` state is a metadata lifecycle state only. It does **not** register a skill for runtime execution, grant tool permissions, or make imported instructions trusted.

## Storage roots

Yuki's `core.portable_paths.data_root()` uses these rules:

- If `YUKI_HOME` is set, it is the explicit application data root.
- In a source checkout with repository-local `config.yaml`, the repository root remains the data root for developer compatibility.
- Installed applications use the platform's per-user data directory by default.

The current CLI external catalog is placed under the configured workspace as `external_skill_catalog`. The JSON skill-pack helper uses `data_root()/skill_packs`. These are not yet a single unified third-party skill registry. Desktop sharing and packaged-install parity remain open work.

## Security requirements for the remaining implementation

1. Acquire repository content from a trusted transport using an immutable commit SHA; do not resolve a moving branch at install time.
2. Require an explicit skill path when more than one skill is present.
3. Enumerate and preview the complete selected file tree before approval.
4. Reject path traversal, absolute paths, symlinks/reparse points escaping the selected root, hard links where they undermine containment, special files, and files or aggregate trees exceeding explicit limits.
5. Parse manifests with duplicate-key and unsupported-field rejection. Treat every instruction, template, and data file as untrusted content.
6. Never execute scripts or install dependencies implicitly. Any future executable capability must be separate, explicitly opted into, approved per invocation, least-privilege, sandboxed where supported, and audited.
7. Keep CLI and desktop bound to the same owner-scoped registry and approval authority; do not treat a UI state or catalog label as runtime authorization.
8. Test malformed manifests, repository pinning, resource traversal, symlink/reparse-point handling, updates, removal, restart, and owner isolation on supported Windows and Linux targets.

## Current related work

The safe parser and local skill-pack lifecycle live in `core/skill_packs.py`. The quarantined metadata catalog lives in `core/external_skill_catalog.py`. The CLI entry points are in `yuki_cli.py`. The broader implementation and acceptance criteria are tracked in [issue #368](https://github.com/trivenico/Yuki/issues/368).

Do not advertise full Agent Skills compatibility until repository acquisition, resource preservation, shared registry lifecycle, desktop parity, and conformance tests are implemented and passing.
