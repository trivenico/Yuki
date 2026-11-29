import pytest

from core.gate_process_identity import ObservedGateProcessIdentity


def identity(**overrides):
    values = {
        "container_id": "a" * 64,
        "pid": 123,
        "pid_start_time_ticks": 987654,
        "uid": 1000,
        "gid": 1000,
        "pid_namespace_inode": 4026533001,
        "cgroup_inode": 991122,
    }
    values.update(overrides)
    return ObservedGateProcessIdentity(**values)


def test_observed_identity_accepts_complete_linux_process_tuple():
    item = identity()
    assert item.pid == 123
    assert item.pid_start_time_ticks == 987654
    assert item.container_id == "a" * 64


@pytest.mark.parametrize("field,value", [
    ("container_id", "short"),
    ("container_id", "A" * 64),
    ("pid", 0),
    ("pid", True),
    ("pid_start_time_ticks", -1),
    ("uid", -1),
    ("uid", 2**32),
    ("uid", True),
    ("gid", -1),
    ("pid_namespace_inode", 0),
    ("cgroup_inode", 0),
])
def test_observed_identity_rejects_invalid_identity_fields(field, value):
    with pytest.raises(ValueError):
        identity(**{field: value})


def test_observed_identity_is_immutable():
    item = identity()
    with pytest.raises(AttributeError):
        item.pid = 456
