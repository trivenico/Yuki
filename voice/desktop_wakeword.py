"""Desktop bridge for explicitly enabled local wake-word sessions.

The bridge keeps model/device startup off the GUI thread and dispatches wake
notifications through an application-provided event-loop dispatcher. It does
not capture speech, transcribe, call an agent, or authorize any tool.
"""
from __future__ import annotations

from threading import Event, Lock, Thread, current_thread
from typing import Callable

from voice.wakeword_session import WakeWordError, WakeWordSession


class DesktopWakeWordBridge:
    """One desktop-owned, opt-in wake session with UI-safe event delivery."""

    def __init__(
        self,
        session: WakeWordSession,
        *,
        dispatch: Callable[[Callable[[], None]], None],
        on_wake: Callable[[], None],
        on_state: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        if not isinstance(session, WakeWordSession):
            raise TypeError("session must be a WakeWordSession.")
        if not callable(dispatch) or not callable(on_wake):
            raise TypeError("dispatch and on_wake must be callable.")
        if on_state is not None and not callable(on_state):
            raise TypeError("on_state must be callable or None.")
        if on_error is not None and not callable(on_error):
            raise TypeError("on_error must be callable or None.")
        self._session = session
        self._dispatch = dispatch
        self._on_wake = on_wake
        self._on_state = on_state
        self._on_error = on_error
        self._lock = Lock()
        self._enabled = False
        self._closed = False
        self._generation = 0
        self._starter: Thread | None = None
        self._stopper: Thread | None = None
        self._closed_event = Event()

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled and not self._closed

    @property
    def state(self) -> str:
        with self._lock:
            if self._closed:
                return "closed"
            if not self._enabled:
                return "disabled"
        return self._session.state

    def _deliver(self, callback: Callable | None, *args) -> None:
        if callback is None:
            return
        try:
            self._dispatch(lambda: callback(*args))
        except Exception:
            # UI teardown/dispatcher failure must not crash an audio worker.
            pass

    def enable(self) -> None:
        """Record explicit owner opt-in; does not open the microphone."""
        with self._lock:
            if self._closed:
                raise WakeWordError("The desktop wake-word bridge is closed.")
            self._enabled = True
            self._generation += 1
        self._deliver(self._on_state, "enabled")

    def start(self) -> None:
        """Start model/device initialization in a daemon worker after opt-in."""
        with self._lock:
            if self._closed or not self._enabled:
                raise WakeWordError("Explicit wake-word permission is required.")
            if self._starter is not None and self._starter.is_alive():
                raise WakeWordError("Wake-word startup is already in progress.")
            if self._stopper is not None and self._stopper.is_alive():
                raise WakeWordError("Wake-word shutdown is still in progress.")
            generation = self._generation
            worker = Thread(
                target=self._start_worker,
                args=(generation,),
                name="yuki-desktop-wakeword-start",
                daemon=True,
            )
            self._starter = worker
            worker.start()

    def _start_worker(self, generation: int) -> None:
        try:
            with self._lock:
                if self._closed or not self._enabled or generation != self._generation:
                    return
            self._session.start()
        except Exception as exc:
            with self._lock:
                active = not self._closed and self._enabled and generation == self._generation
            if active and self._on_error is not None:
                self._deliver(self._on_error, type(exc).__name__)
            if active:
                self._deliver(self._on_state, "failed")
        else:
            with self._lock:
                active = not self._closed and self._enabled and generation == self._generation
            if active:
                self._deliver(self._on_state, self._session.state)
        finally:
            with self._lock:
                if self._starter is current_thread():
                    self._starter = None

    def wake_detected(self) -> None:
        """Adapter callback: enqueue UI notification only; never run chat here."""
        with self._lock:
            if self._closed or not self._enabled:
                return
            generation = self._generation

        def deliver_wake() -> None:
            with self._lock:
                if self._closed or not self._enabled or generation != self._generation:
                    return
            self._on_wake()

        self._deliver(deliver_wake)

    def disable(self) -> None:
        """Immediately revoke event delivery and stop the listener off the UI thread."""
        with self._lock:
            if self._closed:
                return
            self._enabled = False
            self._generation += 1
            if self._stopper is not None and self._stopper.is_alive():
                return
            worker = Thread(
                target=self._stop_worker,
                name="yuki-desktop-wakeword-stop",
                daemon=True,
            )
            self._stopper = worker
            worker.start()
        self._deliver(self._on_state, "stopping")

    def _stop_worker(self) -> None:
        try:
            stopped = self._session.stop()
            self._deliver(self._on_state, "disabled" if stopped else "stopping")
        except Exception as exc:
            if self._on_error is not None:
                self._deliver(self._on_error, type(exc).__name__)
        finally:
            with self._lock:
                if self._stopper is current_thread():
                    self._stopper = None

    def close(self) -> None:
        """Terminally revoke wake events and release local detector/audio resources."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._enabled = False
            self._generation += 1

        def close_worker() -> None:
            try:
                stopped = self._session.close()
                if not stopped and self._on_error is not None:
                    self._deliver(self._on_error, "WakeWordShutdownTimeout")
                self._deliver(self._on_state, "closed")
            except Exception as exc:
                if self._on_error is not None:
                    self._deliver(self._on_error, type(exc).__name__)
            finally:
                self._closed_event.set()

        Thread(
            target=close_worker,
            name="yuki-desktop-wakeword-close",
            daemon=False,
        ).start()

    def wait_closed(self, timeout: float | None = None) -> bool:
        """Wait for terminal microphone/model cleanup from a non-UI shutdown worker."""
        return self._closed_event.wait(timeout)
