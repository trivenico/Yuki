"""CLI lifecycle regression coverage; executed by the later Brain verification gate."""
from main import _close_runtime_resources


class _Closable:
    def __init__(self, name, calls, fail=False):
        self.name = name
        self.calls = calls
        self.fail = fail

    def close(self):
        self.calls.append(self.name)
        if self.fail:
            raise RuntimeError("synthetic close failure")


def test_runtime_resources_close_in_dependency_order(capsys):
    calls = []
    task = _Closable("task", calls)
    conversation = _Closable("conversation", calls)

    _close_runtime_resources(task, conversation)

    assert calls == ["task", "conversation"]
    assert capsys.readouterr().out == ""


def test_one_close_failure_does_not_skip_remaining_resources(capsys):
    calls = []
    task = _Closable("task", calls, fail=True)
    conversation = _Closable("conversation", calls)

    _close_runtime_resources(task, conversation)

    assert calls == ["task", "conversation"]
    assert "durable task runtime could not close cleanly" in capsys.readouterr().out


def test_missing_runtime_is_ignored(capsys):
    calls = []
    _close_runtime_resources(None, _Closable("conversation", calls))

    assert calls == ["conversation"]
    assert capsys.readouterr().out == ""


def test_repeated_shutdown_closes_each_runtime_only_once(capsys):
    calls = []
    task = _Closable("task", calls)
    conversation = _Closable("conversation", calls)

    _close_runtime_resources(task, conversation)
    _close_runtime_resources(task, conversation)

    assert calls == ["task", "conversation"]
    assert capsys.readouterr().out == ""
