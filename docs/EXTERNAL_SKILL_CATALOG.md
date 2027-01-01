# External skill catalog

Yuki's external skill catalog stores imported skill packs as untrusted metadata.
It does not import Python entrypoints, execute scripts, install dependencies, or
grant runtime permissions.

## Owner isolation

Each catalog instance requires an explicit `owner_id`. The catalog derives a
domain-separated SHA-256 namespace from that identity and stores records below
that owner-specific directory. The CLI and desktop both derive the catalog owner from the authenticated
account actor when the supported OS keyring is installed. The CLI requires
`yuki auth login` in that mode and fails closed when the installed credential
backend is unavailable. A source checkout without the optional keyring package
retains a legacy machine-local CLI identity for development; that fallback is
not the packaged authenticated-account path. Desktop composition always
requires a live authenticated desktop identity. No API or presentation caller
may submit an owner ID as request data.

The owner ID is not written into record filenames or exposed by catalog list
operations. This namespace is an isolation boundary, not authentication:
callers are responsible for supplying an identity from the correct trust
boundary.

## Lifecycle

`stage -> quarantined -> reviewed -> enabled -> disabled/revoked`

- Local stage reads a bounded regular file through one open descriptor,
  rejects symlinks and hard links, parses safe Agent Skills metadata and
  records the SHA-256 digest. Metadata supplied to this local operation is not
  independently verified as remote provenance.
- The separate public GitHub CLI importer fetches a pinned full commit SHA,
  resolves the recursive Git tree, verifies the selected regular non-executable
  `SKILL.md` blob against its Git object SHA-1, and records tree/blob/content
  digests. Do not describe local caller-supplied metadata and verified remote
  provenance as the same trust level.
- Review requires explicit confirmation of both security and license review
  and a bounded rationale.
- Enable changes catalog metadata only. It does not load, register, or execute
  the imported skill.
- Update replaces the current source only after explicit confirmation, preserves the prior digest and state in bounded version history, and resets the new version to quarantine so it must be reviewed again.
- Remove is a tombstone: it erases imported instruction text while retaining source digest, provenance and audit history.
- Disable, revoke and remove are explicit, audited state transitions.

All imported instructions remain untrusted data. They must never be promoted
to system/developer instructions or used to bypass normal tool authorization.

## Storage and concurrency

Records are stored as per-skill JSON documents under `data_root()/external_skill_catalog/<owner-namespace>/`. `data_root()` honors `YUKI_HOME`. When `YUKI_HOME` is set, it is the portable application data root. Without it, a source checkout that contains `config.yaml` uses the repository root; installed builds use the OS user data directory (Windows `%LOCALAPPDATA%`/`%APPDATA%`, Linux `$XDG_DATA_HOME` or `~/.local/share`, macOS Application Support). The CLI and desktop resolve the same catalog root and, in authenticated packaged use, the same account-owner namespace. Source-checkout legacy CLI identity mode is a compatibility fallback only; it does not establish desktop account identity.
Writes use fsync followed by atomic replacement. A per-owner lock file uses
OS-level advisory locking (POSIX `flock` or Windows byte-range locking) to
serialize read-modify-write operations across processes; an in-process lock
also serializes threads.

## Runtime boundary

An enabled catalog record is not executable permission. Runtime integration
must bind each invocation to the owner identity, current immutable content
digest, persistent review state, exact registered instance, per-action
approval, and an isolated execution boundary. Until that integration and
adversarial platform tests are complete, imported external skills remain
metadata-only and execution-disabled.

## Import limitation

The CLI supports `yuki skills external add OWNER/REPO --path PATH --commit SHA --id ID`
for public GitHub repositories. The importer resolves the exact commit, obtains
its recursive Git tree, requires one regular non-executable `SKILL.md` blob,
bounds API and blob sizes, and verifies the Git blob SHA-1 object digest before
passing the exact bytes through the existing safe Agent Skills parser and
owner-scoped quarantine catalog. It currently imports only that one document;
it does not fetch sibling resources or produce a complete multi-file preview.
The pinned tree scan additionally inventories recognized dependency-manifest
filenames recursively within the selected skill directory, but only when the
entry is a regular non-executable Git blob (`type=blob`, `mode=100644`).
Directory entries whose names resemble manifests and executable manifest-named
files are not treated as declarations; executable and symlink entries remain
separately reported as unsupported tree paths. Selected regular manifest blobs are fetched from the same pinned tree,
bounded by file/count/aggregate limits, and verified against their Git blob
object digests before read-only inspection. The inspector inventories simple
numeric Python requirements, conservative npm dependency declarations, PEP 621
strings in `pyproject.toml`, and setuptools runtime/build/extra strings in
`setup.cfg`. Results remain partial where markers, URLs, dynamic metadata,
transitive dependencies, native ABI or GPU compatibility are unresolved.
Unsupported lockfiles and build formats remain unknown; absence of a recognized
manifest is not proof that a skill has no dependencies.
Local-directory resource handling and remote GitHub resource acquisition are
separate capabilities and must not be conflated. The commit SHA must be the full 40-character
immutable object ID; branch names and tags are not accepted. Redirects are
restricted to HTTPS `api.github.com`. The importer does not clone repositories,
follow submodules, execute code, install dependencies, or use ambient private
repository credentials. Private repositories are not supported by this
unauthenticated importer.

Example:

```sh
yuki skills external add OWNER/REPO --path skills/research/SKILL.md \\
  --commit FULL_40_CHARACTER_COMMIT_SHA --id owner.research
```

The resulting record remains quarantined and execution-disabled. Repository,
path, commit, tree and blob provenance are independently checked against the
GitHub API and Git object hash. The owner must still review security and license
rights. The CLI now exposes a read-only `compatibility` assessment for declared
runtime requirements. It checks supported numeric Python/package version
constraints, declared platforms and command availability without installing
packages or executing commands. Unsupported version syntax and malformed
metadata are reported as unknown. It does not infer undeclared dependencies,
resolve transitive dependencies, validate native ABI/GPU/CUDA compatibility,
or establish execution safety. The desktop management UI supports owner-scoped list, inspect, compatibility assessment, pinned add, update, review, enable/disable, revoke and remove operations. Remote sibling-resource acquisition/preview, private-repository support, and external skill execution remain unimplemented.

## Desktop integration

The shared desktop controller composes `AuthenticatedDesktopSkillCatalog`
from the trusted `AuthenticatedDesktopIdentity` and the session manager. The
authenticated facade exposes list, inspect, compatibility assessment, stage,
update, review, enable, disable, revoke and remove operations. These are
controller APIs; a complete end-user desktop management screen is still a
separate UI deliverable.
The facade derives its owner namespace from `identity.actor_id`; it accepts no
owner ID from presentation code. Every list, read, stage, review, enable,
disable and revoke operation revalidates the live session before and after the
catalog operation. A session verification failure fails closed and the shared
desktop bridge logs out both chat and specialist surfaces.

Desktop list and detail results omit raw imported instruction text. The
underlying catalog remains metadata-only. An enabled state is not an execution
grant, and the desktop integration does not load imported code or register
external handlers. In authenticated packaged use, the CLI and desktop resolve the same account
owner namespace. The source-checkout legacy CLI fallback is intentionally
separate from authenticated desktop identity.


## Declaring runtime requirements

A skill may place a bounded `runtime_requirements` mapping inside its standard
frontmatter `metadata` mapping. For example:

```yaml
metadata:
  runtime_requirements:
    python: ">=3.10,<3.13"
    platforms: ["linux", "windows"]
    packages:
      requests: ">=2.20,<3"
    commands: ["git"]
```

Run `yuki skills external compatibility SKILL_ID` to assess the declaration
against the current local environment. The report is advisory and read-only;
it does not alter quarantine/review/enable state. Numeric dotted versions and
simple comparison clauses (`>=`, `<=`, `==`, `!=`, `>`, `<`) are supported.
Unsupported PEP 440 syntax, missing declarations and malformed metadata are
not guessed. A positive report is not approval to execute the skill.


## Bounded dependency-manifest inspection

The pinned GitHub importer performs read-only inspection of selected regular
manifest blobs inside the skill directory. Each fetched blob is checked against
the immutable Git tree entry, declared size and Git object SHA-1. Inspection is
bounded to 32 files, 256 KiB per file and 1 MiB total. The parser supports simple numeric Python requirement clauses, a conservative
package.json dependency-name inventory, bounded PEP 621 dependency-string
inventory from `pyproject.toml`, and setuptools runtime/build/extra requirement
strings from `setup.cfg`. Python 3.10 uses the declared conditional
`tomli` fallback; Python 3.11+ uses `tomllib`. TOML dependency strings are
inventoried, not resolved or declared compatible. Duplicate JSON keys,
malformed TOML and duplicate/malformed `setup.cfg` options are rejected. Includes, direct URLs, VCS references, environment
markers, npm semver, workspace aliases, lifecycle scripts, lockfiles, native
ABI/GPU needs, transitive dependencies and dynamic metadata remain
unresolved/unknown. No
package is installed and no script or skill code is executed. Partial
inspection is not a compatibility or execution-safety approval.
