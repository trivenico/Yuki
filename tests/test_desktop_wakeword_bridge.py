import queue
import threading
import time
import unittest

from voice.desktop_wakeword import DesktopWakeWordBridge
from voice.wakeword_session import WakeWordError, WakeWordSession


class _Audio:
    def __init__(self, frames=()):
        self.frames = queue.Queue()
        for frame in frames:
            self.frames.put(frame)
        self.started = threading.Event()
        self.closed = threading.Event()

    def start(self):
        self.started.set()

    def read(self):
        return self.frames.get(timeout=2)

    def stop(self):
        self.frames.put(None)

    def close(self):
        self.closed.set()


class _Detector:
    def __init__(self):
        self.closed = threading.Event()

    def process(self, frame):
        return frame == b"wake"

    def close(self):
        self.closed.set()


class DesktopWakeWordBridgeTests(unittest.TestCase):
    def _wait(self, predicate, timeout=2):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()

    def _build(self, frames=()):
        source = _Audio(frames)
        detector = _Detector()
        holder = {}
        wakes = []
        states = []
        errors = []
        session = WakeWordSession(
            audio_source_factory=lambda: source,
            detector_factory=lambda: detector,
            on_wake=lambda: holder["bridge"].wake_detected(),
        )
        bridge = DesktopWakeWordBridge(
            session,
            dispatch=lambda callback: callback(),
            on_wake=lambda: wakes.append("wake"),
            on_state=states.append,
            on_error=errors.append,
        )
        holder["bridge"] = bridge
        return bridge, source, detector, wakes, states, errors

    def test_construction_and_enable_never_open_microphone(self):
        bridge, source, detector, wakes, states, errors = self._build()
        self.assertFalse(bridge.enabled)
        bridge.enable()
        self.assertTrue(bridge.enabled)
        self.assertFalse(source.started.is_set())
        self.assertFalse(detector.closed.is_set())
        bridge.close()
        self.assertTrue(bridge.wait_closed(2))
        self.assertEqual(bridge.state, "closed")
        self.assertFalse(source.started.is_set())
        self.assertEqual(wakes, [])

    def test_start_runs_listener_and_dispatches_wake_once(self):
        bridge, source, detector, wakes, states, errors = self._build([b"noise!", b"wake"])
        bridge.enable()
        bridge.start()
        self.assertTrue(self._wait(lambda: bool(wakes)))
        self.assertEqual(wakes, ["wake"])
        self.assertTrue(source.closed.is_set())
        self.assertTrue(detector.closed.is_set())
        self.assertEqual(errors, [])
        bridge.close()

    def test_disable_revokes_queued_wake_before_ui_delivery(self):
        bridge, source, detector, wakes, states, errors = self._build([b"wake"])
        queued = []
        bridge._dispatch = queued.append
        bridge.enable()
        # Deliver the opt-in state callback, then begin listening.
        queued.pop(0)()
        bridge.start()
        self.assertTrue(self._wait(lambda: len(queued) >= 2))
        # The wake callback is queued but has not been delivered.
        bridge.disable()
        for callback in list(queued):
            callback()
        self.assertEqual(wakes, [])
        self.assertTrue(self._wait(source.closed.is_set))
        bridge.close()

    def test_start_requires_explicit_enable_and_close_is_terminal(self):
        bridge, source, detector, wakes, states, errors = self._build()
        with self.assertRaises(WakeWordError):
            bridge.start()
        bridge.close()
        self.assertTrue(bridge.wait_closed(2))
        self.assertEqual(bridge.state, "closed")
        self.assertFalse(source.started.is_set())
        with self.assertRaises(Exception):
            bridge.enable()
        self.assertFalse(bridge.enabled)

    def test_invalid_dispatch_does_not_crash_audio_lifecycle(self):
        bridge, source, detector, wakes, states, errors = self._build([b"wake"])
        bridge._dispatch = lambda callback: (_ for _ in ()).throw(RuntimeError("UI closed"))
        bridge.enable()
        bridge.start()
        self.assertTrue(self._wait(source.closed.is_set))
        self.assertEqual(wakes, [])
        bridge.close()


if __name__ == "__main__":
    unittest.main()
