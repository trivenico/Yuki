# Windows Desktop Backup Can Traverse Directory Junctions Outside the Source

**Severity:** Medium (P2)  
**Area:** Desktop backup source confinement  
**Status:** Confirmed by static review; Windows runtime reproduction not performed

## Finding

The desktop backup inventory in `ui/desktop/backup.py::_inventory` attempts to reject symbolic links:

- It checks `root.is_symlink()` for the source root.
- It walks the tree with `os.walk(root, followlinks=False)`.
- It rejects directory entries only when `Path.is_symlink()` is true.
- It rejects file entries when `Path.is_symlink()` is true or the entry is not a regular file.

On Windows, directory junctions are reparse-point directories but are not necessarily reported as symbolic links by `Path.is_symlink()`. Python's `os.walk` does not treat every reparse-point directory as a symbolic link. As a result, a junction below the selected source root can be traversed and its target files can enter the inventory even when the target is outside the intended source tree. The project supports Python 3.10+, while `Path.is_junction()` was only added in Python 3.12, so the current checks do not provide a version-independent junction guard.

The later archive-path validation constrains names inside the archive, but it does not constrain the physical origin of the files being read. This is distinct from archive path traversal during restore.

## Impact

A backup can unintentionally include files from outside the selected Yuki profile/workspace if that tree contains a directory junction. This can disclose unrelated local files into the encrypted backup artifact and cause the archive to exceed configured size/file-count limits. It also violates the documented source boundary and makes backup contents dependent on external directory targets.

The issue requires a junction to be present in the selected source tree; this report does not claim that a default Yuki installation creates one.

## Evidence

- `ui/desktop/backup.py::_inventory` uses `os.walk(..., followlinks=False)`.
- Directory and file rejection relies on `Path.is_symlink()`; no Windows reparse-point attribute or junction check is present.
- `pyproject.toml` declares `requires-python = ">=3.10"`.
- The inventory resolves the source root but does not verify that each traversed directory remains physically beneath that root.

## Recommendation

Reject Windows reparse points before descending into any directory or opening any file. On supported Python versions, use `Path.is_junction()` when available, but retain a compatible Windows check for Python 3.10/3.11 using `lstat()` and `st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT`. Do not rely on `followlinks=False` as a general reparse-point boundary.

For stronger confinement, open and inspect entries without following reparse points, and verify each traversed directory/file's resolved location remains under the canonical source root. Add Windows tests that create a junction from a source subdirectory to an external directory and assert backup creation fails without reading or archiving the target. Include file symlink and junction variants where supported.

## Validation

Static code review only. No Windows junction was created and no backup runtime test was executed during this audit pass.
