from __future__ import annotations

import pytest

from core.execution_gate_identity import LinuxGateExecTransitionObserver


def test_exec_observer_rejects_nul_in_expected_argv_before_procfs_access(tmp_path):
    observer = LinuxGateExecTransitionObserver(proc_root=str(tmp_path / "proc"))

    with pytest.raises(ValueError, match="expected_argv contains an invalid argument"):
        observer.wait_for_exec(
            gate_pid=123,
            expected_uid=1000,
            expected_argv=("python\\x00--invalid",),
        )
