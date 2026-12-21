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
- Acquire one explicitly selected skill directory from GitHub using a pinned immutable commit, complete recursive tree, bounded resource preview and verified Git blob object IDs.
- When a selected tree contains unsupported resources (including executable files), return a metadata-only compatibility report with the unsupported paths/reasons and `installable=false`; do not fetch unsupported blob contents, request install approval, or publish any files.
- Recognize common runtime/package/build manifests by filename (Python, Node, Rust, Go, Ruby, PHP, Java/Gradle, Conda, Docker and common tool-version files, Nix/pixi/devbox, Deno/Bun, Swift/CMake, Taskfile and deployment manifests) and report them as incomplete compatibility before fetching their blob contents. These files are not installed or executed.
- Install supported data-only resources through the interactive local CLI command `yuki skills external install`. The CLI displays the pinned source/resource summary, requires confirmation, issues a short-lived single-use approval bound to the owner/source/full tree digest, and atomically publishes the files with provenance.
- Update an existing repository/path through `yuki skills external update --repository OWNER/REPO --commit IMMUTABLE_SHA --skill-path PATH`. The command requires an already installed matching source, re-fetches and verifies the complete new pinned tree, repeats explicit owner confirmation and single-use approval, then installs the new immutable version alongside the old one. It never overwrites or deletes the previous version.
- Inspect installed versions through `yuki skills external installed-list` and `yuki skills external installed-show INSTALL_ID`. Inventory verifies owner binding, provenance, exact resource membership, path safety, content hashes, Git blob IDs and the canonical tree digest.
- Remove an exact installed version through `yuki skills external uninstall INSTALL_ID`, with explicit confirmation, revalidation under the installer inter-process lock and atomic rename to a private tombstone before cleanup.
- Keep staged external entries quarantined until explicit security and license review. Record review, enable, disable, and revoke transitions with a bounded audit history.
- Provide CLI inspection and lifecycle commands under `yuki skills`; external catalog operations explicitly report that they do not enable execution.
- Provide an authenticated desktop Skills page for listing, inspecting and removing the exact installed desktop-owned version after confirmation. The page verifies provenance and resource integrity through the same registry primitives as the CLI; it does not execute imported content.
- Remove locally installed JSON skill packs through the existing `remove_skill_pack` helper.

## Explicitly not supported yet

- Fetching a moving branch or resolving an unpinned repository revision at install time.
- A hosted/web/desktop owner-approval flow; the current one-shot approval store is local-CLI-only and its local owner identifier is not a network authentication credential.
- Desktop install/update UI, atomic active-version switching, and automatic runtime rollback. The current CLI `update` command is a side-by-side immutable install only; because imported skills remain data-only and have no active pointer, it does not switch execution or activate a version.
- Exhaustively detecting runtime/dependency requirements expressed in natural-language instructions, arbitrary custom manifests, or dynamically referenced files. Filename-based detection covers common ecosystem manifests, lockfiles, toolchain selectors and build/deployment descriptors; it is a conservative early warning, not a complete dependency analyzer or compatibility guarantee.
- A unified installed-skill registry shared by the CLI and desktop UI. Desktop inventory currently uses a separate `external_skills/desktop-installed/<opaque-account-digest>` root because the CLI's local profile owner ID is not the authenticated desktop account ID; sharing requires an explicit, reviewed account-linking flow.
- Desktop install/update UI; those operations remain available through the guarded CLI workflow. The desktop page currently supports list, inspect and confirmed removal only.
- Automatic dependency installation, script execution, or shell/tool activation.

The external catalog's `enabled` state is a metadata lifecycle state only. It does **not** register a skill for runtime execution, grant tool permissions, or make imported instructions trusted.

## Storage roots

Yuki's `core.portable_paths.data_root()` uses these rules:

- If `YUKI_HOME` is set, it is the explicit application data root.
- In a source checkout with repository-local `config.yaml`, the repository root remains the data root for developer compatibility.
- Installed applications use the platform's per-user data directory by default.

The current CLI external catalog is placed under the configured workspace as `external_skill_catalog`. The pinned GitHub installer publishes immutable version directories under `external_skills/installed` and records short-lived one-shot approvals in `skill-install-approvals.sqlite3`. Installed-version inventory and removal are available in the local CLI; `update` adds a side-by-side immutable version while preserving prior versions. The authenticated desktop page currently manages its own `external_skills/desktop-installed/<opaque-account-digest>` owner namespace for inventory, inspection and confirmed removal. The CLI and desktop registries are intentionally not shared until a secure local-owner/account linking mechanism is implemented. Atomic active-version switching and automatic rollback are not implemented. The JSON skill-pack helper uses `data_root()/skill_packs`. These are not yet a single unified third-party skill registry.

## Security requirements for the remaining implementation

1. Acquire repository content from the bounded GitHub HTTPS transport using an immutable commit SHA; do not resolve a moving branch at install time. The local CLI may use `GITHUB_TOKEN` from the process environment for API rate limits; credentials never belong in URLs or provenance.
2. Require an explicit skill path when more than one skill is present.
3. Enumerate and preview the complete selected file tree before approval.
4. Reject path traversal, absolute paths, symlinks/reparse points escaping the selected root, hard links where they undermine containment, special files, and files or aggregate trees exceeding explicit limits.
5. Parse manifests with duplicate-key and unsupported-field rejection. Treat every instruction, template, and data file as untrusted content.
6. Never execute scripts or install dependencies implicitly. Any future executable capability must be separate, explicitly opted into, approved per invocation, least-privilege, sandboxed where supported, and audited.
7. Before unifying CLI and desktop storage, implement an explicit local-owner/account linking flow. Never infer that a CLI profile owner and authenticated desktop actor are the same identity; do not treat a UI state or catalog label as runtime authorization.
8. Test malformed manifests, repository pinning, resource traversal, symlink/reparse-point handling, updates, removal, restart, and owner isolation on supported Windows and Linux targets.

## Current related work

The safe parser and local skill-pack lifecycle live in `core/skill_packs.py`. The quarantined metadata catalog lives in `core/external_skill_catalog.py`. The CLI entry points are in `yuki_cli.py`. The broader implementation and acceptance criteria are tracked in [issue #368](https://github.com/trivenico/Yuki/issues/368).

Do not advertise full Agent Skills compatibility until repository acquisition, resource preservation, shared registry lifecycle, desktop parity, and conformance tests are implemented and passing.

## Installed version inventory and removal

The local CLI exposes the full data-only installed resource lifecycle:

- `yuki skills external installed-list` — list owner-owned installed versions after validating provenance, the complete resource set, file hashes and canonical tree digest.
- `yuki skills external installed-show INSTALL_ID` — inspect one exact installed version with the same integrity checks.
- `yuki skills external uninstall INSTALL_ID` — prompt for confirmation, revalidate under the installer inter-process lock, then atomically move the exact version to a private tombstone before removing it.

The registry fails closed on foreign-owner provenance, missing/extra files, symlinks, altered bytes, invalid portable paths and inconsistent tree digests. These commands only manage data-only installed files; they do not enable skill execution. If tombstone cleanup fails after the atomic rename, the removal is logically complete and a cleanup-pending diagnostic is reported; the partially deleted directory is not restored. The `update` command adds a newly approved immutable version beside existing versions; it does not overwrite, activate, or automatically roll back a version. Atomic active-version switching and rollback remain future version-management work.

### Installed resource path integrity hardening

The installer and installed-version inventory reject case-folding collisions in every path component, not just complete filenames. They also reject file-versus-directory prefix conflicts (for example, a resource named `notes.md` alongside `notes.md/child.txt`). Inventory checks every parent component for symlinks before opening a resource and enforces the same resource-count, per-file and aggregate size limits as acquisition. This protects case-insensitive filesystems and prevents provenance tampering from turning inventory into an unbounded or symlink-following file read.


### CLI/desktop registry integration review — 20 December 2026

The shared-registry acceptance criterion remains blocked by two independent
identity and storage roots; changing only the directory would be unsafe.

- The CLI lifecycle in `yuki_cli.py` derives its local actor using
  `load_or_create_local_owner_id(workspace)`. Its installed-version path is
  currently `workspace/external_skills/installed`, and its approval store is
  `workspace/skill-install-approvals.sqlite3`.
- The native desktop launcher in `ui/desktop/launch.py` prepares
  `desktop_data_root()` and obtains an authenticated `actor_id` from
  `DesktopSessionManager`. `desktop_data_root()` resolves to
  `data_root()/.yuki`; the desktop currently has no installed-skill lifecycle
  surface using the CLI registry.
- The registry itself correctly binds provenance to an `owner_id`; it must
  not be weakened to make records visible across these identity domains.

The safe next design is a single host-owned profile/owner mapping shared by
CLI and desktop, with an authenticated desktop session resolving to that
stable owner identifier. The shared root and approval-store lifecycle must be
derived from the same portable-path policy, and CLI commands must not accept
an arbitrary owner ID. Existing workspace-local installations need an explicit,
owner-verified migration plan; do not silently copy records or relabel
provenance. Only after identity continuity, migration, lock semantics and
cross-process concurrency are tested should the CLI and desktop point at the
same registry.

Until then, keep the CLI-only inventory/update/removal behavior, keep external
skills data-only, and do not claim desktop parity or a unified per-user
registry.

## CLI and desktop ownership boundary (20 December 2026)

The current implementations deliberately use different identity authorities and
storage roots. This is why changing only the installed-skill directory path
would not create a safe shared registry.

| Surface | Current owner authority | Current data location |
|---|---|---|
| Local CLI | `load_or_create_local_owner_id(workspace)`, persisted as the local-only `local-owner-id` file | Configured workspace: `external_skills/installed`, `external_skill_catalog`, and `skill-install-approvals.sqlite3` |
| Authenticated desktop | `DesktopSessionManager.current_identity().actor_id`, resolved from the authenticated account session | `desktop_data_root()` (normally `data_root()/.yuki`); no installed third-party skill lifecycle is currently composed here |

The CLI local owner ID is explicitly not an authentication credential. The
desktop actor ID is an authenticated account identifier. They must not be
treated as interchangeable, derived from each other, or replaced by a
caller-supplied value. A path-only change could expose one local profile's
installed records to another account, or make existing installations
inaccessible without a recoverable migration.

### Required convergence design

Before enabling one packaged per-user registry across CLI and desktop:

1. Define one host-owned profile/owner mapping service. It must accept a
   desktop actor only after the desktop session manager verifies the live
   session; it must never accept an actor ID from a CLI argument or UI field.
2. Define CLI authentication semantics for multi-account packaged installs.
   If CLI remains a single local profile, keep its registry separate rather
   than silently sharing it with authenticated desktop accounts.
3. Specify a versioned migration from workspace-local installed records and
   approval state. Preserve immutable provenance and owner binding; never
   rewrite owner IDs merely because a directory was moved.
4. Make migration crash-recoverable and idempotent. Verify every resource
   digest, tree digest, provenance record, and owner association before
   publishing the new registry. Retain the old registry until verification
   and rollback acceptance complete.
5. Add cross-platform tests for two desktop accounts, CLI/desktop isolation,
   logout/session revocation, interrupted migration, duplicate installs,
   concurrent install/remove, corrupt provenance, and rollback.
6. Expose desktop list/inspect/update/remove only after the same authenticated
   owner and one-shot approval contracts are enforced by the host. Imported
   skills remain data-only and quarantined; metadata enablement does not grant
   execution authority.

Until these gates are implemented, the desktop must not read or mutate the
CLI's installed-skill directory, and the CLI must not impersonate a desktop
account. The current CLI lifecycle is useful but is not desktop lifecycle
parity or a unified packaged registry.


## Desktop installed-skill management

The authenticated desktop UI exposes a Skills page for the active account. It can list verified desktop-owned installations, inspect pinned repository/commit/path and integrity metadata, and remove one exact version only after an explicit confirmation dialog. It does not install or update from the desktop UI yet; use the guarded CLI install/update commands for those operations. Desktop installs are stored under the configured workspace's `external_skills/desktop-installed/<opaque-account-digest>` root and are not silently mixed with the CLI's local-profile registry. This separation is intentional until a trusted account-linking flow exists.
