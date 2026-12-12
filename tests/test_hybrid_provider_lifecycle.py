"""Hybrid provider lifecycle and ownership regression coverage."""
import threading
import time

import pytest

from providers.hybrid import HybridProvider


class BlockingProvider:
    def __init__(self, result="ok"):
        self.result = result
        self.started = threading.Event()
        self.release = threading.Event()
        self.closed = 0
        self.available = True

    def is_available(self):
        return self.available

    def probe(self):
        return True

    def generate(self, prompt):
        self.started.set()
        if not self.release.wait(2):
            raise TimeoutError("test provider was not released")
        return self.result

    def close(self):
        self.closed += 1


def test_owned_hybrid_close_waits_for_active_generation():
    local = BlockingProvider("local-result")
    hybrid = HybridProvider(local, owns_providers=True)
    result = []
    invocation = threading.Thread(target=lambda: result.append(hybrid.generate("hello")))
    invocation.start()
    assert local.started.wait(1)

    shutdown = threading.Thread(target=hybrid.close)
    shutdown.start()
    time.sleep(0.02)
    assert shutdown.is_alive()
    assert local.closed == 0

    local.release.set()
    invocation.join(1)
    shutdown.join(1)
    assert not invocation.is_alive()
    assert not shutdown.is_alive()
    assert result == ["local-result"]
    assert local.closed == 1


def test_owned_hybrid_close_retries_only_failed_child_cleanup():
    local = BlockingProvider()
    cloud = BlockingProvider()
    attempts = {"cloud": 0}

    def flaky_close():
        attempts["cloud"] += 1
        if attempts["cloud"] == 1:
            raise RuntimeError("temporary close failure")
        cloud.closed += 1

    cloud.close = flaky_close
    hybrid = HybridProvider(local, cloud, cloud_tasks=("research",), owns_providers=True)

    with pytest.raises(RuntimeError, match="could not be closed"):
        hybrid.close()
    assert local.closed == 1
    assert attempts["cloud"] == 1
    # A child has already been closed: routing must stay disabled until cleanup retries.
    with pytest.raises(RuntimeError, match="cleanup is incomplete"):
        hybrid.generate("must not reach a closed child")

    hybrid.close()
    assert local.closed == 1
    assert attempts["cloud"] == 2
    assert cloud.closed == 1

    hybrid.close()
    assert attempts["cloud"] == 2


def test_external_hybrid_close_does_not_close_children():
    local = BlockingProvider()
    cloud = BlockingProvider()
    hybrid = HybridProvider(local, cloud, cloud_tasks=("research",))
    hybrid.close()
    assert local.closed == 0
    assert cloud.closed == 0
    with pytest.raises(RuntimeError, match="closed"):
        hybrid.generate("hello")


def test_hybrid_cloud_route_remains_explicit_and_local_first():
    local = BlockingProvider("local")
    cloud = BlockingProvider("cloud")
    local.release.set()
    cloud.release.set()
    hybrid = HybridProvider(local, cloud, cloud_tasks=("research",), owns_providers=False)

    assert hybrid.generate("general") == "local"
    assert hybrid.generate_for("research", "query") == "cloud"
    assert hybrid.probe() is True
