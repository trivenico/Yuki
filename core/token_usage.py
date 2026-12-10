"""Local, bounded token-usage accounting for provider responses.

Counts are exact only when the provider supplies usage metadata. Otherwise callers
may record an explicitly marked estimate; estimates must never be presented as exact.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading


@dataclass(frozen=True)
class UsageEvent:
    session_id: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    estimated: bool
    created_at: str


class TokenUsageTracker:
    MAX_EVENTS = 10_000
    MAX_FILE_BYTES = 4 * 1024 * 1024

    def __init__(
        self, path=None, *, session_id="default", alert_threshold=100_000,
        spike_multiplier=3.0,
    ):
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 100:
            raise ValueError("session_id must be non-empty text of at most 100 characters")
        self.path = Path(path).expanduser().absolute() if path else None
        if isinstance(alert_threshold, bool) or not isinstance(alert_threshold, int) or alert_threshold < 1:
            raise ValueError("alert_threshold must be a positive integer")
        if (isinstance(spike_multiplier, bool)
                or not isinstance(spike_multiplier, (int, float))
                or not 1 < spike_multiplier <= 100):
            raise ValueError("spike_multiplier must be greater than one and at most 100")
        self.session_id = session_id
        self.alert_threshold = alert_threshold
        self.spike_multiplier = float(spike_multiplier)
        self._lock = threading.RLock()
        self._events = self._load()

    @staticmethod
    def _validate_event(item):
        expected = {
            "session_id", "provider", "model", "input_tokens",
            "output_tokens", "estimated", "created_at",
        }
        if not isinstance(item, dict) or set(item) != expected:
            raise RuntimeError("Usage log contains an invalid event shape")
        if (not isinstance(item["session_id"], str) or not item["session_id"]
                or len(item["session_id"]) > 100):
            raise RuntimeError("Usage log contains an invalid session identity")
        if (not isinstance(item["provider"], str) or not item["provider"].strip()
                or len(item["provider"]) > 80):
            raise RuntimeError("Usage log contains an invalid provider")
        if not isinstance(item["model"], str) or len(item["model"]) > 120:
            raise RuntimeError("Usage log contains an invalid model")
        for name in ("input_tokens", "output_tokens"):
            value = item[name]
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_000_000:
                raise RuntimeError("Usage log contains an invalid token count")
        if not isinstance(item["estimated"], bool):
            raise RuntimeError("Usage log contains an invalid estimate flag")
        created_at = item["created_at"]
        if not isinstance(created_at, str) or len(created_at) > 64:
            raise RuntimeError("Usage log contains an invalid timestamp")
        try:
            parsed = datetime.fromisoformat(created_at)
        except ValueError as exc:
            raise RuntimeError("Usage log contains an invalid timestamp") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise RuntimeError("Usage log timestamps must be timezone-aware")
        return UsageEvent(**item)

    def _load(self):
        if self.path is None:
            return []
        if self.path.is_symlink():
            raise RuntimeError("Usage log must be a regular non-symlink file")
        if not self.path.exists():
            return []
        if not self.path.is_file():
            raise RuntimeError("Usage log must be a regular non-symlink file")
        try:
            if self.path.stat().st_size > self.MAX_FILE_BYTES:
                raise RuntimeError("Usage log exceeds the maximum file size")
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Usage log is unreadable; it was not overwritten.") from exc
        if not isinstance(raw, list) or len(raw) > self.MAX_EVENTS:
            raise RuntimeError("Usage log has invalid structure or exceeds event limit")
        return [self._validate_event(item) for item in raw]

    @staticmethod
    def _count(value, label):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_000_000:
            raise ValueError(f"{label} must be an integer from 0 to 10000000")
        return value

    def record(self, *, provider, model="", input_tokens, output_tokens, estimated=False):
        if not isinstance(provider, str) or not provider.strip() or len(provider) > 80:
            raise ValueError("provider must be a non-empty short string")
        if not isinstance(model, str) or len(model) > 120:
            raise ValueError("model must be a short string")
        if not isinstance(estimated, bool):
            raise ValueError("estimated must be boolean")
        event = UsageEvent(
            session_id=self.session_id, provider=provider.strip(), model=model,
            input_tokens=self._count(input_tokens, "input_tokens"),
            output_tokens=self._count(output_tokens, "output_tokens"),
            estimated=estimated, created_at=datetime.now(timezone.utc).isoformat(),
        )
        with self._lock:
            if len(self._events) >= self.MAX_EVENTS:
                raise RuntimeError("Usage event limit reached; archive or clear the log.")
            self._events.append(event)
            try:
                self._save()
            except Exception:
                self._events.pop()
                raise
            return {"event": asdict(event), "summary": self.summary()}

    def summary(self):
        with self._lock:
            events = [e for e in self._events if e.session_id == self.session_id]
            total_input = sum(e.input_tokens for e in events)
            total_output = sum(e.output_tokens for e in events)
            previous = events[-2].input_tokens + events[-2].output_tokens if len(events) >= 2 else None
            current = events[-1].input_tokens + events[-1].output_tokens if events else 0
            alerts = []
            if total_input + total_output >= self.alert_threshold:
                alerts.append("session_token_threshold")
            if previous and current > previous * self.spike_multiplier:
                alerts.append("usage_spike")
            return {
                "session_id": self.session_id, "calls": len(events),
                "input_tokens": total_input, "output_tokens": total_output,
                "total_tokens": total_input + total_output,
                "exact_events": sum(not e.estimated for e in events),
                "estimated_events": sum(e.estimated for e in events),
                "alerts": alerts,
            }

    def _save(self):
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise RuntimeError("Refusing to replace a symbolic-link usage log")
        payload = json.dumps(
            [asdict(event) for event in self._events],
            ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        if len(payload) > self.MAX_FILE_BYTES:
            raise RuntimeError("Usage log exceeds the maximum file size")
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=str(self.path.parent),
        )
        temporary = Path(temporary_name)
        try:
            if os.name == "posix":
                os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            if os.name == "posix":
                self.path.chmod(0o600)
                directory_fd = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        except Exception:
            try:
                os.close(descriptor)
            except OSError:
                pass
            temporary.unlink(missing_ok=True)
            raise
