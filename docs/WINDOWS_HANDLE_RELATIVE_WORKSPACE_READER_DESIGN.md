# Windows Handle-Relative Workspace Reader: Design and Acceptance Contract

**Status:** Proposed implementation design; no Windows backend is implemented by this document  
**Scope:** Secure workspace listing, reading, and bounded search on supported Windows local filesystems  
**Security posture until implementation:** Windows workspace access remains unavailable and fails closed

## 1. Why this work is required

The POSIX reader uses a pinned workspace directory descriptor and opens each child relative to the already-open parent with `dir_fd` and `O_NOFOLLOW`. Windows does not expose an equivalent through Python's standard `os.open` interface. The current code therefore rejects Windows rather than falling back to path-based `Path.resolve()`, `open()`, or `read_text()`.

A correct Windows implementation must preserve the same core property: every component is opened relative to a trusted, already-open parent directory handle, and the final bytes are read from the exact handle whose identity and attributes were checked.

This document is a design target, not proof that the API sequence is safe or implemented. The backend must be reviewed and tested on real Windows runners before it is enabled.

## 2. Candidate native API boundary

Use a small, isolated Windows backend (preferably a separately testable native helper or carefully audited `ctypes` adapter) around:

- `NtCreateFile` from `winternl.h` to open one path component relative to a parent directory handle via `OBJECT_ATTRIBUTES.RootDirectory`.
- `GetFileInformationByHandleEx` to query metadata from the returned handle.
- `ReadFile` (or a bounded native read wrapper) to read from that same final file handle.
- `CloseHandle` for deterministic handle lifetime.

Microsoft documents that a non-null `OBJECT_ATTRIBUTES.RootDirectory` makes `ObjectName` relative to that directory handle. Microsoft also documents `FILE_OPEN_REPARSE_POINT` behavior, but its published `FILE_DIRECTORY_FILE` compatibility list is restrictive. Do not assume arbitrary combinations of native create flags are supported.

References:
- [NtCreateFile (Win32)](https://learn.microsoft.com/windows/win32/api/winternl/nf-winternl-ntcreatefile)
- [OBJECT_ATTRIBUTES](https://learn.microsoft.com/windows/win32/api/ntdef/ns-ntdef-_object_attributes)
- [GetFileInformationByHandleEx](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-getfileinformationbyhandleex)
- [FILE_STANDARD_INFO](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_standard_info)
- [FILE_ID_INFO](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_id_info)

### API usage constraints

1. Keep all native structure layouts, calling conventions, status conversion, handle ownership, and architecture differences inside one module. No native handles or raw NTSTATUS values should leak into the higher-level reader API.
2. Use a trusted volume/root anchor and traverse each component individually using a live parent handle. Do not open an untrusted full path and then attempt to prove afterward that it remained beneath the workspace.
3. For every relative component open, set the documented root-directory handle and use an object-manager reparse rejection policy (for example, `OBJ_DONT_REPARSE` only where the target SDK/runtime contract is confirmed). Validate the exact flag availability and behavior on supported Windows versions. If the required reparse rejection cannot be established, fail closed.
4. Open directories as directories and the final file as a non-directory file. Do not combine `FILE_DIRECTORY_FILE` and `FILE_OPEN_REPARSE_POINT` merely by analogy with POSIX `O_NOFOLLOW`; the documented compatible-option list for directory opens does not establish that combination as supported.
5. Query `FileAttributeTagInfo`, `FileStandardInfo`, and `FileIdInfo` on the opened handle. Reject reparse points, wrong object types, delete-pending objects, unsupported metadata, and regular files with `NumberOfLinks != 1` where the single-link policy applies.
6. Build stable identity from volume serial number plus the 128-bit file ID. Keep the handle open while validating and reading. The identity is an opaque local filesystem identity, not a globally permanent identifier; pair it with content digest and observed metadata for source provenance.
7. Read at most the configured byte limit plus one byte from the already-validated handle. Do not close and reopen by pathname between validation and read. Hash the exact byte sequence returned by that handle.
8. Treat unsupported filesystems, network redirectors, removable media, cloud placeholders, unusual reparse providers, and API errors as unsupported until explicitly validated. No fallback to ordinary pathname operations.

#### Current API-contract finding (must be treated as a blocker)

The public documentation does **not currently establish the complete security contract needed by this reader**:

- The general `OBJECT_ATTRIBUTES` documentation describes `OBJ_DONT_REPARSE` as refusing reparse traversal, and the Windows SDK headers define the flag. However, the user-mode `NtCreateFile` documentation describes the accepted `Attributes` values more narrowly and does not explicitly confirm this flag in combination with a filesystem `RootDirectory` handle.
- Microsoft Q&A reports that this combination was observed working on a specific Windows 11 build. That is useful implementation evidence, not a cross-version, cross-filesystem or filter-driver guarantee.
- The documented `FILE_DIRECTORY_FILE` compatibility list does not include `FILE_OPEN_REPARSE_POINT`. Do not use that undocumented combination as a directory-open strategy.
- Win32 `CreateFileW(FILE_FLAG_OPEN_REPARSE_POINT)` can open/inspect a final reparse object, but does not by itself document rejection of every intermediate reparse during path resolution.

Relevant references:
- [NtCreateFile user-mode API contract](https://learn.microsoft.com/windows/win32/api/winternl/nf-winternl-ntcreatefile)
- [OBJECT_ATTRIBUTES and OBJ_DONT_REPARSE](https://learn.microsoft.com/windows/win32/api/ntdef/ns-ntdef-_object_attributes)
- [Microsoft Q&A: user-mode NtCreateFile and OBJ_DONT_REPARSE](https://learn.microsoft.com/en-us/answers/questions/6056645/does-user-mode-ntcreatefile-support-obj-dont-repar)
- [Microsoft Q&A: FILE_DIRECTORY_FILE compatibility](https://learn.microsoft.com/en-us/questions/6042972/is-file-directory-file-compatible-with-file-open-r)

Therefore, treat `NtCreateFile + RootDirectory + OBJ_DONT_REPARSE` as a **candidate requiring an explicit supportability review**, not an already-approved production security primitive. A successful test on one Windows build is insufficient. Obtain a supportable contract for the supported OS/filesystem matrix, or keep Windows workspace access disabled. If no documented, stable user-mode contract can be established, do not ship this backend.

## 3. Root pinning and traversal protocol

### Establish the trusted root

- Obtain the configured workspace from trusted application configuration, not request arguments.
- Reject device namespace paths, UNC/network paths, mapped network drives, alternate data streams, and unsupported volume types unless separately approved and tested.
- Resolve the volume/root anchor once, then open the workspace root by traversing components from that trusted anchor using handle-relative opens.
- Record the root's volume identity and file ID. Keep the root handle alive for the reader lifetime.
- Verify the opened root's expected identity and configured ownership/ACL policy before publishing the reader.
- Do not rely on `Path.resolve()` followed by opening the resolved string as a security boundary.

### Open a child

For a relative path:
1. Parse and validate a bounded workspace-relative path. Reject absolute, drive-qualified, UNC, device namespace, empty, dot-dot, NUL, alternate-stream, and policy-blocked components.
2. Start from a duplicate/reference to the pinned root handle.
3. For each intermediate component, open exactly one directory relative to the current directory handle; reject reparse points and non-directory objects; query and retain its identity.
4. Open the final component relative to its pinned parent handle as a non-directory file; reject reparse points and non-regular objects.
5. Query identity, link count, attributes, size and delete-pending state from the final handle.
6. Read bounded bytes from this exact handle, compute SHA-256, and return bytes plus immutable identity/provenance metadata.
7. Close all intermediate handles in reverse order on every success and failure path. The root handle remains owned by the reader.

For listing/search, enumerate names from an already-open directory handle with a bounded buffer and entry budget. Every returned child is opened/validated relative to that directory handle before its type or content is trusted. Never enumerate with recursive pathname globbing.

## 4. Authorization integration

The current central authorization resource model is path-oriented. A secure backend must avoid a gap where a policy check is performed for one path observation but content is later opened through a different filesystem object.

- Normalize the user-supplied relative path lexically before policy evaluation; do not follow reparse points to derive the authorization resource.
- Obtain central authorization for the workspace-relative resource and action.
- Open the path component-by-component under the pinned root and collect stable identity for every traversed directory plus the final file.
- Bind the resulting short-lived read grant to principal, workspace, normalized relative path, policy revision, action, expiry, and observed file identity.
- Revalidate the grant and relevant policy revision before returning content and before activating a Knowledge Core generation.
- If the path resolves to a different identity than the grant, the parent identity changes, authorization is revoked, or any step is ambiguous, discard the content and deny.
- A path rename or replacement must not silently redirect a grant to a different object. Reauthorization is required for the new identity/path.
- Search must authorize the base directory and each candidate source under the same central policy. A broad directory grant must not automatically imply access to every child unless policy explicitly says so.

The grant and identity checks belong in the central workspace reader/authorization boundary, not in each caller such as KnowledgeIndexer.

## 5. File consistency and provenance

A file handle pins the opened object, but does not by itself promise an immutable content snapshot if another process already has a writable handle.

- Hash the exact bytes read and return that digest with the stable file identity.
- Capture size and relevant metadata before and after the read. Reject if identity changes, the file becomes delete-pending, size changes unexpectedly, or the backend cannot establish a coherent bounded read.
- Knowledge indexing must re-open and verify the same identity and digest before activating a generation. If the source has changed or is no longer authorized, abort activation.
- Do not claim the file was immutable during reading unless the implementation uses and proves a stronger snapshot/locking mechanism.
- Do not use timestamps alone as identity or change detection.

## 6. Required Windows race and adversarial tests

Run these tests on real Windows CI, not just mocked handles:

### Reparse and path traversal
- Junction, directory symlink, file symlink, mount-point reparse, cloud/provider reparse, and unknown reparse tag at every path component.
- Replace a directory with a junction between component validation and child open.
- Replace the final file with a reparse point between policy authorization and open.
- Absolute, drive-relative, UNC, `\\?\`, `\\.\`, alternate data stream, dot-dot, mixed separator, trailing-dot/space, and case-normalization edge cases.

### Identity and replacement
- Replace or rename each parent directory after it is opened.
- Replace the final file before open, after open, and during bounded read.
- Compare volume/file IDs for hardlink aliases; enforce single-link policy on final regular files.
- Delete-pending file and directory cases.
- File ID unsupported, zeroed, unstable, or unsupported filesystem behavior must fail closed.

### Resource and handle safety
- FIFO/device/socket-like objects and directories passed as files.
- Huge file, file growth during read, short reads, read errors, invalid UTF-8, and byte-limit plus-one behavior.
- Handle leak checks over repeated success, denial, timeout, cancellation, and exceptions.
- Concurrent close/use and reader shutdown behavior.
- Directory with millions of entries; enumeration must stay within configured memory, time, and entry budgets.

### Authorization
- Policy revocation between grant and open, during read, and before return.
- Principal/workspace mismatch and caller-supplied identity spoofing.
- Same relative path replaced by a different file ID.
- A parent directory identity changes while the path string remains the same.
- Search base permission does not expose unauthorized children.

### Compatibility
- Supported Windows versions and architectures.
- NTFS baseline; ReFS and other filesystems only if explicitly supported.
- Long paths and Unicode normalization/case behavior.
- Windows Defender/AV, indexing service, and ordinary editor handles coexisting without weakening no-reparse guarantees.
- Native API entry points missing, unexpected NTSTATUS, and unsupported flags all fail closed.

## 7. Public Python interface

The higher-level code should depend on a platform-neutral interface only:

- `open_workspace_root(config) -> WorkspaceRoot`
- `WorkspaceRoot.open_directory(relative_path) -> DirectoryHandle`
- `DirectoryHandle.list_entries(limits) -> bounded entries`
- `WorkspaceRoot.open_regular_file(relative_path, grant, limits) -> AuthorizedFile`
- `AuthorizedFile.read_bounded(max_bytes) -> bytes`
- `AuthorizedFile.identity -> FileIdentity`
- `AuthorizedFile.sha256 -> digest after read`
- `close()` / context-manager lifecycle for every handle owner

The POSIX implementation uses descriptor-relative operations. The Windows implementation uses the reviewed native handle-relative backend. Callers must not branch on platform or fall back to pathname I/O.

The central reader must own authorization, auditing, path-to-identity binding, limits, and platform selection. Knowledge Core and specialist tools consume only this interface.

## 8. Rollout gates

1. Keep Windows workspace list/read/search and Knowledge indexing disabled until a native backend exists.
2. Prototype the native API adapter in isolation with a narrow test harness and a written API/flag compatibility review.
3. Pass reparse-point and parent-replacement race tests on real Windows.
4. Integrate the backend behind the platform-neutral reader interface; no caller-specific native code.
5. Pass the full authorization, identity, handle-lifetime, resource-bound, and compatibility matrix.
6. Enable only on validated Windows versions/filesystems behind an explicit feature flag.
7. Remove the fail-closed platform guard only in the same change that includes the tested backend and CI evidence.

No security guarantee in this document should be represented as implemented until the code and test evidence exist.
