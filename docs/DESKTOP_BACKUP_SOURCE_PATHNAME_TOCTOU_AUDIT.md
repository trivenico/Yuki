# Desktop Backup Source Inventory Has a Pathname TOCTOU Read Race

**Severity:** Medium (P2)  
**Area:** Desktop backup source confinement and data integrity  
**Status:** Confirmed by static review; concurrent filesystem race not reproduced

## Finding

The encrypted backup creator validates source entries in _inventory(), but later reopens those entries by pathname while building the tar archive.

The inventory rejects symlinks and non-regular files at check time. However, the returned Path objects are not pinned to the inspected file identities. Later, create_encrypted_backup() reads ordinary files with item.read_bytes() and opens SQLite files through a pathname-based sqlite3.connect(item.resolve().as_uri() + "?mode=ro", uri=True). Additional files are similarly checked with lstat() and then read later by pathname.

A process able to modify the source tree can replace an inventoried file, or a directory component leading to it, after validation and before the read. The later pathname open follows the replacement. In particular, a regular file can be replaced with a symlink to a file outside the selected source tree after _inventory() has accepted it. Archive path validation constrains the stored name, not the physical file that supplies its bytes.

This is distinct from the Windows junction traversal issue: it applies to replacement after validation, including ordinary file symlinks and directory-component swaps.

## Impact

A concurrent writer with filesystem access to the source can cause backup creation to read data outside the selected profile/workspace or to archive content different from the inventory that was validated. This can disclose unrelated local data into the encrypted backup and undermine the expectation that the archive represents the selected source tree.

The attack requires the source tree (or a parent component) to be mutable by the competing process during backup. First-party maintenance fencing does not constrain arbitrary external processes.

## Evidence

- _inventory() checks Path.is_symlink() and Path.is_file(), then returns pathnames.
- create_encrypted_backup() later reads non-SQLite paths using item.read_bytes().
- SQLite paths are later opened through a resolved pathname, not through a handle pinned during inventory.
- additional_files are checked with lstat() and later reopened by pathname.
- No file identity comparison or no-follow open is performed at the actual read point.

## Recommendation

Bind validation to the actual object being read. On POSIX, traverse from an already-open source directory using directory file descriptors and openat-style operations with O_NOFOLLOW; verify each opened component and final descriptor with fstat(), and read from that descriptor. For SQLite, use a safe snapshot strategy that cannot silently reopen a substituted pathname (for example, copy the validated descriptor into a private staging file before opening the snapshot database).

On Windows, use handle-based opens that reject reparse points and verify the final path/volume identity against the approved root. Avoid a check-then-reopen sequence for additional files as well. Where platform-specific safe SQLite handle integration is unavailable, fail closed or clearly constrain the source directory to a private location not writable by untrusted concurrent processes.

Add race-oriented tests that pause after inventory, replace a validated file with an external symlink (and replace a parent directory where feasible), then resume backup creation. Assert the backup rejects the changed source and never reads the external target.

## Validation

Static code review only. No concurrent replacement test or platform runtime test was performed during this audit pass.
