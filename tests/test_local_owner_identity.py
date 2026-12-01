from __future__ import annotations

import os
import stat

import pytest

from core.local_owner_identity import load_or_create_local_owner_id


def test_local_owner_identity_is_stable_and_private(tmp_path):
    root = tmp_path / "nested" / "workspace"
    first = load_or_create_local_owner_id(root)
    second = load_or_create_local_owner_id(root)

    assert first == second
    assert first.startswith("local-")
    assert (root / "local-owner-id").read_text(encoding="ascii").strip() == first
    if os.name == "posix":
        assert stat.S_IMODE((root / "local-owner-id").stat().st_mode) == 0o600
        assert stat.S_IMODE(root.stat().st_mode) == 0o700


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission checks")
def test_local_owner_identity_rejects_broad_file_permissions(tmp_path):
    root = tmp_path / "workspace"
    owner_id = load_or_create_local_owner_id(root)
    path = root / "local-owner-id"
    path.chmod(0o640)

    with pytest.raises(RuntimeError, match="permissions are too broad"):
        load_or_create_local_owner_id(root)


@pytest.mark.skipif(os.name == "nt", reason="POSIX hard-link semantics")
def test_local_owner_identity_rejects_hard_linked_file(tmp_path):
    root = tmp_path / "workspace"
    load_or_create_local_owner_id(root)
    path = root / "local-owner-id"
    os.link(path, root / "unexpected-link")

    with pytest.raises(RuntimeError, match="single-link regular file"):
        load_or_create_local_owner_id(root)
