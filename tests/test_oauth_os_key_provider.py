import base64
import hashlib
import multiprocessing
import os
import time
import stat
import tempfile
import unittest
from pathlib import Path
import sys
from unittest.mock import patch

from core.oauth_os_key_provider import OSKeyringOAuthKeyProvider, OAuthOSKeyStoreError


class MemoryCredentialBackend:
    def __init__(self):
        self.values = {}
        self.fail_reads = False
        self.fail_writes = False
        self.fail_username = None

    def get_password(self, service, username):
        if self.fail_reads:
            raise RuntimeError("backend detail")
        return self.values.get((service, username))

    def set_password(self, service, username, password):
        if self.fail_writes or username == self.fail_username:
            raise RuntimeError("backend detail")
        self.values[(service, username)] = password


def _exercise_process_lock(start, active, maximum, error_count):
    try:
        provider = OSKeyringOAuthKeyProvider(
            service_name="test-yuki-multiprocess",
            backend=MemoryCredentialBackend(),
        )
        start.wait(10)
        with provider._process_lock():
            with active.get_lock():
                active.value += 1
                maximum.value = max(maximum.value, active.value)
            time.sleep(0.15)
            with active.get_lock():
                active.value -= 1
    except Exception:
        with error_count.get_lock():
            error_count.value += 1


class OSKeyringOAuthKeyProviderTests(unittest.TestCase):
    def setUp(self):
        self.backend = MemoryCredentialBackend()
        self.provider = OSKeyringOAuthKeyProvider(service_name="test-yuki", backend=self.backend)

    def test_explicit_initialization_and_stable_keys(self):
        with self.assertRaisesRegex(OAuthOSKeyStoreError, "not_initialized"):
            self.provider.current_key()
        self.provider.initialize()
        key_id, key = self.provider.current_key()
        self.assertEqual(len(key), 32)
        self.assertEqual(self.provider.get_key(key_id), key)
        self.assertEqual(len(self.provider.hmac_key()), 32)
        restarted = OSKeyringOAuthKeyProvider(service_name="test-yuki", backend=self.backend)
        self.assertEqual(restarted.current_key(), (key_id, key))
        self.assertEqual(restarted.hmac_key(), self.provider.hmac_key())

    def test_rotation_retains_historical_keys(self):
        self.provider.initialize()
        old_id, old_key = self.provider.current_key()
        new_id = self.provider.rotate()
        active_id, active_key = self.provider.current_key()
        self.assertNotEqual(old_id, new_id)
        self.assertEqual(active_id, new_id)
        self.assertNotEqual(old_key, active_key)
        self.assertEqual(self.provider.get_key(old_id), old_key)
        self.assertEqual(set(self.provider.key_ids()), {old_id, new_id})

    def test_missing_active_key_fails_closed_without_replacement(self):
        self.provider.initialize()
        self.backend.values.pop((self.provider._service, self.provider._USERNAME_ACTIVE))
        with self.assertRaisesRegex(OAuthOSKeyStoreError, "integrity_failure"):
            self.provider.current_key()
        self.assertIsNone(self.backend.values.get((self.provider._service, self.provider._USERNAME_ACTIVE)))

    def test_initialize_rejects_ready_marker_with_missing_or_unindexed_active_key(self):
        self.provider.initialize()
        active = self.backend.values[(self.provider._service, self.provider._USERNAME_ACTIVE)]
        self.backend.values.pop((self.provider._service, self.provider._KEY_PREFIX + active))
        with self.assertRaisesRegex(OAuthOSKeyStoreError, "historical_key_unavailable"):
            self.provider.initialize()
        self.assertEqual(
            self.backend.values[(self.provider._service, self.provider._USERNAME_MARKER)],
            "ready",
        )

        # Restore the key but corrupt the index so the active pointer is no longer
        # authorized by the provider's published key inventory.
        self.backend.values[(self.provider._service, self.provider._KEY_PREFIX + active)] = base64.b64encode(b"k" * 32).decode()
        self.backend.values[(self.provider._service, self.provider._USERNAME_INDEX)] = "[]"
        with self.assertRaisesRegex(OAuthOSKeyStoreError, "integrity_failure"):
            self.provider.initialize()

    def test_interrupted_bootstrap_is_not_silently_reinitialized(self):
        self.backend.values[(self.provider._service, self.provider._USERNAME_MARKER)] = "initializing"
        with self.assertRaisesRegex(OAuthOSKeyStoreError, "initialization_incomplete"):
            self.provider.initialize()

    def test_corrupt_hmac_and_missing_historical_key_fail_closed(self):
        self.provider.initialize()
        old_id, _ = self.provider.current_key()
        self.backend.values[(self.provider._service, self.provider._USERNAME_HMAC)] = base64.b64encode(b"x").decode()
        with self.assertRaisesRegex(OAuthOSKeyStoreError, "integrity_failure"):
            self.provider.hmac_key()
        self.backend.values[(self.provider._service, self.provider._USERNAME_HMAC)] = base64.b64encode(b"h" * 32).decode()
        self.backend.values.pop((self.provider._service, self.provider._KEY_PREFIX + old_id))
        with self.assertRaisesRegex(OAuthOSKeyStoreError, "historical_key_unavailable"):
            self.provider.get_key(old_id)

    def test_backend_errors_are_sanitized(self):
        self.provider.initialize()
        self.backend.fail_reads = True
        with self.assertRaisesRegex(OAuthOSKeyStoreError, "read_failed") as raised:
            self.provider.current_key()
        self.assertNotIn("backend detail", str(raised.exception))

    @unittest.skipUnless(sys.platform == "win32", "Windows reparse-point semantics only")
    def test_process_lock_rejects_windows_reparse_point(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_name = "yuki-oauth-" + hashlib.sha256(
                self.provider._service.encode("utf-8")
            ).hexdigest() + ".lock"
            root = Path(directory)
            target = root / "target.lock"
            target.write_bytes(b"not the lock")
            link = root / lock_name
            try:
                link.symlink_to(target)
            except OSError:
                self.skipTest("Windows symlink creation is unavailable")
            with patch("core.oauth_os_key_provider.tempfile.gettempdir", return_value=directory):
                with self.assertRaisesRegex(OAuthOSKeyStoreError, "lock_unsafe"):
                    with self.provider._process_lock():
                        self.fail("reparse-point lock target must never be acquired")

    @unittest.skipUnless(os.name == "posix", "POSIX directory ownership semantics only")
    def test_process_lock_rejects_permissive_non_sticky_temp_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory).chmod(0o777)
            with patch("core.oauth_os_key_provider.tempfile.gettempdir", return_value=directory):
                with self.assertRaisesRegex(OAuthOSKeyStoreError, "lock_unsafe"):
                    with self.provider._process_lock():
                        self.fail("unsafe temporary directory must never be used")
            self.assertFalse(
                (Path(directory) / f"yuki-oauth-locks-{os.getuid()}").exists()
            )

    def test_process_lock_is_owner_private_and_released_after_use(self):
        lock_name = "yuki-oauth-" + hashlib.sha256(
            self.provider._service.encode("utf-8")
        ).hexdigest() + ".lock"
        lock_path = os.path.join(
            tempfile.gettempdir(), f"yuki-oauth-locks-{os.getuid()}", lock_name
        ) if os.name == "posix" else os.path.join(tempfile.gettempdir(), lock_name)
        with self.provider._process_lock():
            info = os.stat(lock_path)
            self.assertTrue(stat.S_ISREG(info.st_mode))
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        # A second acquisition proves the OS lock was released normally.
        with self.provider._process_lock():
            self.assertTrue(os.path.exists(lock_path))

    @unittest.skipUnless(os.name in {"posix", "nt"}, "advisory process locks require POSIX or Windows")
    def test_process_lock_serializes_separate_processes(self):
        context = multiprocessing.get_context("spawn")
        start = context.Event()
        active = context.Value("i", 0)
        maximum = context.Value("i", 0)
        error_count = context.Value("i", 0)
        processes = [
            context.Process(target=_exercise_process_lock, args=(start, active, maximum, error_count))
            for _ in range(2)
        ]
        for process in processes:
            process.start()
        start.set()
        for process in processes:
            process.join(10)
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join()
                self.fail("process lock test child did not finish")
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(error_count.value, 0, "child process failed while acquiring lock")
        self.assertEqual(maximum.value, 1, "critical sections overlapped across processes")

    def test_interrupted_rotation_keeps_previous_active_key_usable(self):
        self.provider.initialize()
        old_id, old_key = self.provider.current_key()
        self.backend.fail_username = self.provider._USERNAME_ACTIVE
        with self.assertRaisesRegex(OAuthOSKeyStoreError, "write_failed"):
            self.provider.rotate()
        current_id, current_key = self.provider.current_key()
        self.assertEqual(current_id, old_id)
        self.assertEqual(current_key, old_key)
        # Index publication precedes active-pointer publication. The newly
        # indexed historical key remains readable, while the old key stays active.
        ids = self.provider.key_ids()
        self.assertEqual(len(ids), 2)
        self.assertEqual(ids[0], old_id)
        self.assertEqual(len(self.provider.get_key(ids[1])), 32)

    def test_interrupted_rotation_before_index_publication_keeps_old_key_usable(self):
        self.provider.initialize()
        old_id, old_key = self.provider.current_key()
        old_index = self.backend.values[(self.provider._service, self.provider._USERNAME_INDEX)]
        self.backend.fail_username = self.provider._USERNAME_INDEX
        with self.assertRaisesRegex(OAuthOSKeyStoreError, "write_failed"):
            self.provider.rotate()
        self.assertEqual(self.provider.current_key(), (old_id, old_key))
        self.assertEqual(
            self.backend.values[(self.provider._service, self.provider._USERNAME_INDEX)],
            old_index,
        )

    def test_backend_write_failure_does_not_publish_ready_state(self):
        self.backend.fail_writes = True
        with self.assertRaisesRegex(OAuthOSKeyStoreError, "write_failed"):
            self.provider.initialize()
        self.assertNotEqual(
            self.backend.values.get((self.provider._service, self.provider._USERNAME_MARKER)),
            "ready",
        )


if __name__ == "__main__":
    unittest.main()
