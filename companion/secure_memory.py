"""Optional AES-256-GCM encrypted local companion memory.

The encryption key is stored in the operating-system keyring, never beside the
ciphertext. This backend deliberately fails closed when a secure keyring is not
available; it never silently falls back to plaintext.
"""
from __future__ import annotations

import base64
import json
import os
import stat
import hmac
import math
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from companion.memory import MemoryStore
from core.json_file_store import file_lock

_SERVICE = "yuki-companion-memory"
_ACCOUNT = "default"
_AAD = b"yuki-companion-memory:v1"


def _read_bounded_regular_file(path: Path, max_bytes: int) -> bytes:
    """Read a bounded single-link regular file, rejecting symlinks."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    before = None if nofollow else path.lstat()
    if before is not None and stat.S_ISLNK(before.st_mode):
        raise ValueError("symbolic links are not accepted")
    fd = os.open(path, os.O_RDONLY | nofollow)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size < 0
            or info.st_size > max_bytes
            or (before is not None and (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino))
        ):
            raise ValueError("unsafe bounded file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("bounded file exceeded limit while reading")
        return data
    finally:
        os.close(fd)


class EncryptedMemoryStore(MemoryStore):
    VERSION = 1
    MAX_FILE_BYTES = 10 * 1024 * 1024

    def __init__(
        self, path: str | Path = "yuki_memory.enc.json", *,
        keyring_module=None, aesgcm_class=None, keyring_account: str = _ACCOUNT,
    ):
        super().__init__(path)
        if not isinstance(keyring_account, str) or not keyring_account.strip() or len(keyring_account) > 128:
            raise ValueError("keyring_account must be non-empty bounded text.")
        self._keyring_account = keyring_account
        try:
            if keyring_module is None:
                import keyring as keyring_module
            if aesgcm_class is None:
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM as aesgcm_class
        except ImportError as exc:
            raise RuntimeError(
                "Encrypted memory dependencies are missing; install requirements-memory-security.txt."
            ) from exc
        try:
            backend = keyring_module.get_keyring()
            priority = getattr(backend, "priority", 0)
            if not isinstance(priority, (int, float)) or priority <= 0:
                raise RuntimeError("No secure operating-system keyring backend is available.")
        except Exception as exc:
            raise RuntimeError("A secure operating-system keyring is required for encrypted memory.") from exc
        self._keyring = keyring_module
        self._aesgcm = aesgcm_class
        self._key = self._load_or_create_key()

    def _load_or_create_key(self) -> bytes:
        try:
            encoded = self._keyring.get_password(_SERVICE, self._keyring_account)
            if encoded is None and self._keyring_account != _ACCOUNT and self.path.exists():
                # One-time, lossless migration from the original shared keyring
                # account. Never generate a replacement key for existing ciphertext.
                legacy = self._keyring.get_password(_SERVICE, _ACCOUNT)
                if legacy is None:
                    raise RuntimeError("An existing encrypted memory file has no keyring key.")
                self._keyring.set_password(_SERVICE, self._keyring_account, legacy)
                encoded = self._keyring.get_password(_SERVICE, self._keyring_account)
                if encoded != legacy:
                    raise RuntimeError("Could not verify migrated memory key.")
            if encoded is None and self.path.exists():
                raise RuntimeError("An existing encrypted memory file has no keyring key.")
            if encoded is None:
                key = os.urandom(32)
                self._keyring.set_password(_SERVICE, self._keyring_account, base64.b64encode(key).decode("ascii"))
                encoded = self._keyring.get_password(_SERVICE, self._keyring_account)
            key = base64.b64decode(encoded, validate=True)
            if len(key) != 32:
                raise ValueError("invalid key length")
            return key
        except Exception as exc:
            raise RuntimeError("Could not safely access the Yuki memory encryption key.") from exc

    def export_key_for_encrypted_backup(self, profile_id: str) -> bytes:
        """Return authenticated key metadata for inclusion only inside an encrypted archive."""
        from core.profile_identity import profile_memory_keyring_account
        if self._keyring_account != profile_memory_keyring_account(profile_id):
            raise RuntimeError("Memory key does not belong to the requested profile.")
        payload = {
            "schema_version": 1,
            "profile_id": profile_id,
            "key": base64.b64encode(self._key).decode("ascii"),
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")

    @staticmethod
    def import_key_from_encrypted_backup(
        payload: bytes, profile_id: str, *, keyring_module, memory_path: str | Path,
    ) -> bool:
        """Install a verified backup DEK in the OS keyring; return whether a key was created."""
        from core.profile_identity import profile_memory_keyring_account
        if not isinstance(payload, bytes) or len(payload) > 2048:
            raise RuntimeError("Portable memory key metadata is invalid.")
        try:
            metadata = json.loads(payload.decode("utf-8"))
            if (
                not isinstance(metadata, dict)
                or set(metadata) != {"schema_version", "profile_id", "key"}
                or metadata.get("schema_version") != 1
                or metadata.get("profile_id") != profile_id
                or not isinstance(metadata.get("key"), str)
            ):
                raise ValueError("invalid portable key metadata")
            key = base64.b64decode(metadata["key"], validate=True)
            if len(key) != 32:
                raise ValueError("invalid portable memory key length")
            memory_file = Path(memory_path).expanduser()
            info = memory_file.lstat()
            if (
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size <= 0 or info.st_size > EncryptedMemoryStore.MAX_FILE_BYTES
            ):
                raise ValueError("invalid encrypted memory file")
            envelope = json.loads(memory_file.read_text(encoding="utf-8"))
            if (
                not isinstance(envelope, dict)
                or envelope.get("version") != EncryptedMemoryStore.VERSION
                or not isinstance(envelope.get("nonce"), str)
                or not isinstance(envelope.get("ciphertext"), str)
            ):
                raise ValueError("invalid encrypted memory envelope")
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
            if len(nonce) != 12 or len(ciphertext) < 16:
                raise ValueError("invalid encrypted memory payload")
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, _AAD)
            entries = json.loads(plaintext.decode("utf-8"))
            EncryptedMemoryStore._validate_entries(entries)
            # The retention profile is a separate encrypted sidecar and is
            # included by the desktop backup inventory. Authenticate and
            # validate it before installing the portable key into the OS keyring.
            retention_path = memory_file.with_name(memory_file.name + ".retention.enc")
            try:
                retention_bytes = _read_bounded_regular_file(retention_path, 16_384)
            except FileNotFoundError:
                retention_bytes = None
            if retention_bytes is not None:
                retention_envelope = json.loads(retention_bytes.decode("utf-8"))
                if (
                    not isinstance(retention_envelope, dict)
                    or set(retention_envelope) != {"version", "nonce", "ciphertext"}
                    or retention_envelope.get("version") != 1
                    or not isinstance(retention_envelope.get("nonce"), str)
                    or not isinstance(retention_envelope.get("ciphertext"), str)
                ):
                    raise ValueError("invalid encrypted retention policy envelope")
                retention_nonce = base64.b64decode(retention_envelope["nonce"], validate=True)
                retention_ciphertext = base64.b64decode(retention_envelope["ciphertext"], validate=True)
                if len(retention_nonce) != 12 or len(retention_ciphertext) < 16:
                    raise ValueError("invalid encrypted retention policy payload")
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM
                retention_plaintext = AESGCM(key).decrypt(
                    retention_nonce, retention_ciphertext, _AAD + b":retention-policy:v1",
                )
                retention_policy = json.loads(retention_plaintext.decode("utf-8"))
                if (
                    not isinstance(retention_policy, dict)
                    or set(retention_policy) != {"schema_version", "category_days"}
                    or retention_policy.get("schema_version") != 1
                    or not isinstance(retention_policy.get("category_days"), dict)
                    or set(retention_policy["category_days"]) != {"note", "preference", "lesson"}
                ):
                    raise ValueError("invalid encrypted retention policy schema")
                for days in retention_policy["category_days"].values():
                    if days is not None and (type(days) is not int or not 1 <= days <= 3650):
                        raise ValueError("invalid encrypted retention policy duration")
            backend = keyring_module.get_keyring()
            priority = getattr(backend, "priority", 0)
            if not isinstance(priority, (int, float)) or priority <= 0:
                raise ValueError("secure OS keyring unavailable")
            account = profile_memory_keyring_account(profile_id)
            encoded = base64.b64encode(key).decode("ascii")
            existing = keyring_module.get_password(_SERVICE, account)
            if existing is not None:
                existing_key = base64.b64decode(existing, validate=True)
                if len(existing_key) != 32 or not hmac.compare_digest(existing_key, key):
                    raise ValueError("destination profile already has a different memory key")
                return False
            try:
                keyring_module.set_password(_SERVICE, account, encoded)
                stored = keyring_module.get_password(_SERVICE, account)
                if stored != encoded:
                    raise ValueError("keyring did not persist the imported memory key")
            except Exception:
                # set_password may have committed before reporting an error.
                # Remove only the exact value this operation attempted to add.
                try:
                    if keyring_module.get_password(_SERVICE, account) == encoded:
                        keyring_module.delete_password(_SERVICE, account)
                except Exception:
                    pass
                raise
            return True
        except Exception as exc:
            raise RuntimeError("Could not safely import the encrypted-memory key into the OS keyring.") from exc

    @property
    def _retention_policy_path(self) -> Path:
        return self.path.with_name(self.path.name + ".retention.enc")

    def _read_retention_policy_unlocked(self) -> dict:
        """Read and authenticate the owner-specific category policy sidecar."""
        path = self._retention_policy_path
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 16_384:
                raise RuntimeError("Retention policy has an unsafe file shape.")
            envelope = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(envelope, dict) or envelope.get("version") != 1
                    or not isinstance(envelope.get("nonce"), str)
                    or not isinstance(envelope.get("ciphertext"), str)):
                raise ValueError("invalid retention policy envelope")
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
            if len(nonce) != 12 or len(ciphertext) < 16:
                raise ValueError("invalid retention policy ciphertext")
            plaintext = self._aesgcm(self._key).decrypt(
                nonce, ciphertext, _AAD + b":retention-policy:v1"
            )
            policy = json.loads(plaintext.decode("utf-8"))
            if not isinstance(policy, dict) or set(policy) != {"schema_version", "category_days"}:
                raise ValueError("invalid retention policy payload")
            days = policy["category_days"]
            if (policy["schema_version"] != 1 or not isinstance(days, dict)
                    or set(days) != {"note", "preference", "lesson"}):
                raise ValueError("invalid retention policy categories")
            for value in days.values():
                if value is not None and (type(value) is not int or not 1 <= value <= 3650):
                    raise ValueError("invalid retention policy duration")
            return {"schema_version": 1, "category_days": dict(days)}
        except FileNotFoundError:
            return {"schema_version": 1, "category_days": {
                "note": None, "preference": None, "lesson": None,
            }}
        except Exception as exc:
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError("Encrypted retention policy could not be authenticated.") from exc

    def get_retention_policy(self) -> dict:
        """Read owner-specific category defaults from an authenticated encrypted sidecar."""
        with self._lock, file_lock(self.path):
            return self._read_retention_policy_unlocked()

    def set_retention_policy(self, category: str, days: int | None) -> dict:
        """Set one category's default expiry; existing memories are never rewritten."""
        if category not in {"note", "preference", "lesson"}:
            raise ValueError("category must be note, preference, or lesson.")
        if days is not None and (type(days) is not int or not 1 <= days <= 3650):
            raise ValueError("days must be null or an integer from 1 to 3650.")
        with self._lock, file_lock(self.path):
            current = self._read_retention_policy_unlocked()
            current["category_days"][category] = days
            nonce = os.urandom(12)
            plaintext = json.dumps(current, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ciphertext = self._aesgcm(self._key).encrypt(
                nonce, plaintext, _AAD + b":retention-policy:v1"
            )
            envelope = json.dumps({
                "version": 1, "nonce": base64.b64encode(nonce).decode("ascii"),
                "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
            }, separators=(",", ":"))
            path = self._retention_policy_path
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix=".yuki-retention-", suffix=".tmp", dir=str(path.parent))
            try:
                if os.name == "posix":
                    os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(envelope)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_name, path)
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
            finally:
                try:
                    os.unlink(temp_name)
                except FileNotFoundError:
                    pass
            return {"schema_version": 1, "category_days": dict(current["category_days"])}

    def add(self, text: str, *, category: str = "note", importance: float = 0.5,
            expires_at: str | None = None, provenance: str = "owner_explicit",
            confidence: float | None = None, claim_key: str | None = None,
            claim_value: str | None = None) -> dict:
        """Apply the current category default only when the owner supplied no expiry."""
        if expires_at is None:
            days = self.get_retention_policy()["category_days"].get(category)
            if days is not None:
                expires_at = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
        return super().add(
            text, category=category, importance=importance, expires_at=expires_at,
            provenance=provenance, confidence=confidence,
            claim_key=claim_key, claim_value=claim_value,
        )

    @staticmethod
    def _validate_entries(entries: object) -> list[dict]:
        """Apply the same bounded entry contract before accepting decrypted data."""
        if not isinstance(entries, list) or len(entries) > MemoryStore.MAX_ENTRIES:
            raise ValueError("Memory payload has an invalid structure or exceeds limits.")
        validated = []
        for item in entries:
            if not isinstance(item, dict) or not all(
                key in item for key in ("id", "created_at", "text")
            ):
                raise ValueError("Memory payload contains an invalid entry.")
            if (
                not isinstance(item["id"], str) or not item["id"]
                or not isinstance(item["created_at"], str) or not item["created_at"]
                or not isinstance(item["text"], str)
                or not item["text"].strip() or len(item["text"]) > MemoryStore.MAX_TEXT
            ):
                raise ValueError("Memory payload contains invalid bounded fields.")
            category = item.get("category", "note")
            if category not in {"note", "preference", "lesson"}:
                raise ValueError("Memory payload contains an invalid category.")
            provenance = item.get("provenance", "legacy_unknown")
            if provenance not in {"owner_explicit", "owner_confirmed", "imported", "legacy_unknown"}:
                raise ValueError("Memory payload contains invalid provenance.")
            confidence = item.get("confidence")
            if confidence is not None and (
                isinstance(confidence, bool) or not isinstance(confidence, (int, float))
                or not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0
            ):
                raise ValueError("Memory payload contains invalid confidence.")
            claim_key, claim_value = item.get("claim_key"), item.get("claim_value")
            if claim_key is not None or claim_value is not None:
                try:
                    from core.structured_evidence import normalize_source_claims
                    normalize_source_claims("owner_memory", [{
                        "claim_key": claim_key, "claim_value": claim_value, "text": item["text"],
                    }])
                except (TypeError, ValueError) as exc:
                    raise ValueError("Memory payload contains invalid structured evidence.") from exc
            importance = item.get("importance", 0.5)
            if (
                isinstance(importance, bool) or not isinstance(importance, (int, float))
                or not math.isfinite(importance) or not 0.0 <= importance <= 1.0
            ):
                raise ValueError("Memory payload contains invalid importance.")
            expires_at = item.get("expires_at")
            if expires_at is not None:
                MemoryStore._parse_expiry(expires_at)
            if type(item.get("retention_pinned", False)) is not bool:
                raise ValueError("Memory payload contains invalid retention pin metadata.")
            history = item.get("correction_history", [])
            if not isinstance(history, list) or len(history) > 20:
                raise ValueError("Memory payload contains invalid correction history.")
            for revision in history:
                if (
                    not isinstance(revision, dict)
                    or not isinstance(revision.get("text"), str)
                    or not revision["text"].strip() or len(revision["text"]) > MemoryStore.MAX_TEXT
                    or revision.get("category") not in {"note", "preference", "lesson"}
                    or not isinstance(revision.get("recorded_at"), str)
                    or not revision["recorded_at"].strip() or len(revision["recorded_at"]) > 64
                    or revision.get("provenance", "legacy_unknown") not in {
                        "owner_explicit", "owner_confirmed", "imported", "legacy_unknown"
                    }
                ):
                    raise ValueError("Memory payload contains malformed correction history.")
                revision_confidence = revision.get("confidence")
                if revision_confidence is not None and (
                    isinstance(revision_confidence, bool)
                    or not isinstance(revision_confidence, (int, float))
                    or not math.isfinite(revision_confidence)
                    or not 0.0 <= revision_confidence <= 1.0
                ):
                    raise ValueError("Memory payload contains invalid correction confidence.")
            validated.append(dict(item))
        return validated

    def _load(self) -> list[dict]:
        try:
            if self.path.stat().st_size > EncryptedMemoryStore.MAX_FILE_BYTES:
                raise RuntimeError("Encrypted memory file exceeds the 10 MB safety limit.")
            envelope = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("Encrypted memory file is unreadable; no data was overwritten.") from exc
        if (
            not isinstance(envelope, dict)
            or envelope.get("version") != self.VERSION
            or not isinstance(envelope.get("nonce"), str)
            or not isinstance(envelope.get("ciphertext"), str)
        ):
            raise RuntimeError("Encrypted memory file has an invalid envelope.")
        try:
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
            if len(nonce) != 12 or len(ciphertext) < 16:
                raise ValueError("invalid AES-GCM payload")
            plaintext = self._aesgcm(self._key).decrypt(nonce, ciphertext, _AAD)
            entries = json.loads(plaintext.decode("utf-8"))
        except Exception as exc:
            raise RuntimeError("Encrypted memory authentication failed; data was not changed.") from exc
        return self._validate_entries(entries)

    @property
    def _review_dismissal_path(self) -> Path:
        return self.path.with_name(self.path.name + ".review.enc")

    def _read_dismissed_review_records_unlocked(self) -> dict[tuple[str, str], str]:
        path = self._review_dismissal_path
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1_000_000:
                raise RuntimeError("Encrypted review state has an unsafe file shape.")
            envelope = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("Encrypted review state is unreadable.") from exc
        try:
            if not isinstance(envelope, dict) or envelope.get("version") != 1:
                raise ValueError("invalid review envelope")
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
            if len(nonce) != 12 or len(ciphertext) < 16:
                raise ValueError("invalid review ciphertext")
            raw = json.loads(self._aesgcm(self._key).decrypt(
                nonce, ciphertext, _AAD + b":review-dismissals:v1"
            ).decode("utf-8"))
            records = {}
            if isinstance(raw, list):
                if len(raw) > 20_000:
                    raise ValueError("invalid legacy review dismissal list")
                for pair in raw:
                    if (not isinstance(pair, list) or len(pair) != 2
                            or not all(isinstance(value, str) and 1 <= len(value) <= 128 for value in pair)
                            or pair[0] >= pair[1]):
                        raise ValueError("invalid legacy review dismissal pair")
                    records[(pair[0], pair[1])] = "unknown"
            elif isinstance(raw, dict) and raw.get("schema_version") == 2 and isinstance(raw.get("dismissals"), list):
                if len(raw["dismissals"]) > 20_000:
                    raise ValueError("invalid review dismissal history")
                for item in raw["dismissals"]:
                    if not isinstance(item, dict) or set(item) != {"pair", "dismissed_at"}:
                        raise ValueError("invalid review dismissal record")
                    pair, timestamp = item["pair"], item["dismissed_at"]
                    if (not isinstance(pair, list) or len(pair) != 2
                            or not all(isinstance(value, str) and 1 <= len(value) <= 128 for value in pair)
                            or pair[0] >= pair[1] or not isinstance(timestamp, str) or len(timestamp) > 40):
                        raise ValueError("invalid review dismissal record")
                    records[(pair[0], pair[1])] = timestamp
            else:
                raise ValueError("invalid review dismissal payload")
            return records
        except Exception as exc:
            raise RuntimeError("Encrypted review state authentication failed.") from exc

    def _write_dismissed_review_records_unlocked(self, records: dict[tuple[str, str], str]) -> None:
        path = self._review_dismissal_path
        raw = {"schema_version": 2, "dismissals": [
            {"pair": list(pair), "dismissed_at": timestamp}
            for pair, timestamp in sorted(records.items())
        ]}
        nonce = os.urandom(12)
        plaintext = json.dumps(raw, separators=(",", ":")).encode("utf-8")
        ciphertext = self._aesgcm(self._key).encrypt(nonce, plaintext, _AAD + b":review-dismissals:v1")
        envelope = json.dumps({"version": 1, "nonce": base64.b64encode(nonce).decode("ascii"),
                               "ciphertext": base64.b64encode(ciphertext).decode("ascii")}, separators=(",", ":"))
        if len(envelope.encode("utf-8")) > 1_000_000:
            raise RuntimeError("Encrypted review state exceeds its safety limit.")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".yuki-review-", suffix=".tmp", dir=str(path.parent))
        try:
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(envelope)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        finally:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass

    def dismissed_review_pairs(self) -> set[tuple[str, str]]:
        """Read owner-scoped dismissed pair IDs from a separately encrypted sidecar."""
        from core.json_file_store import file_lock
        with self._lock, file_lock(self._review_dismissal_path):
            return set(self._read_dismissed_review_records_unlocked())

    def review_dismissal_history(self, limit: int = 100) -> list[dict]:
        """Return bounded owner-scoped dismissal history without memory text."""
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        from core.json_file_store import file_lock
        with self._lock, file_lock(self._review_dismissal_path):
            records = self._read_dismissed_review_records_unlocked()
            return [{"left_id": pair[0], "right_id": pair[1], "dismissed_at": timestamp}
                    for pair, timestamp in sorted(records.items(), key=lambda item: item[1], reverse=True)[:limit]]

    def restore_review_pair(self, left_id: str, right_id: str) -> bool:
        """Restore a previously dismissed pair to the review queue."""
        from core.json_file_store import file_lock
        if (not isinstance(left_id, str) or not isinstance(right_id, str)
                or not left_id or not right_id or left_id == right_id
                or len(left_id) > 128 or len(right_id) > 128):
            raise ValueError("Two distinct bounded memory IDs are required.")
        pair = tuple(sorted((left_id, right_id)))
        path = self._review_dismissal_path
        with self._lock, file_lock(path):
            dismissed = self._read_dismissed_review_records_unlocked()
            if pair not in dismissed:
                return False
            del dismissed[pair]
            self._write_dismissed_review_records_unlocked(dismissed)
            return True

    def dismiss_review_pair(self, left_id: str, right_id: str) -> bool:
        """Persist a pair dismissal without exposing IDs in plaintext storage."""
        from core.json_file_store import file_lock
        if (not isinstance(left_id, str) or not isinstance(right_id, str)
                or not left_id or not right_id or left_id == right_id
                or len(left_id) > 128 or len(right_id) > 128):
            raise ValueError("Two distinct bounded memory IDs are required.")
        pair = tuple(sorted((left_id, right_id)))
        path = self._review_dismissal_path
        with self._lock, file_lock(path):
            dismissed = self._read_dismissed_review_records_unlocked()
            if pair in dismissed:
                return False
            dismissed[pair] = datetime.now(timezone.utc).isoformat()
            if len(dismissed) > 20_000:
                oldest = sorted(dismissed.items(), key=lambda item: item[1])[:len(dismissed) - 20_000]
                for old_pair, _ in oldest:
                    del dismissed[old_pair]
            self._write_dismissed_review_records_unlocked(dismissed)
            return True

    def _save(self, entries: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        nonce = os.urandom(12)
        plaintext = json.dumps(
            entries[-self.MAX_ENTRIES:], ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        ciphertext = self._aesgcm(self._key).encrypt(nonce, plaintext, _AAD)
        envelope = json.dumps({
            "version": self.VERSION,
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }, separators=(",", ":"))
        if len(envelope.encode("utf-8")) > EncryptedMemoryStore.MAX_FILE_BYTES:
            raise RuntimeError("Encrypted memory file would exceed the 10 MB safety limit.")
        fd, temp_name = tempfile.mkstemp(prefix=".yuki-memory-", suffix=".tmp", dir=str(self.path.parent))
        try:
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(envelope)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, self.path)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        finally:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
