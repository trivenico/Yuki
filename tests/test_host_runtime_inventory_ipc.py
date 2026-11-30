import os
import socket
import subprocess
import sys
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path

from core.authenticated_runtime_inventory import AuthenticatedRuntimeInventoryProvider
from core.host_runtime_inventory import RuntimeInventoryError
from core.host_runtime_inventory_ipc import (
    HostRuntimeInventoryAgent,
    UnixSocketRuntimeInventoryProbe,
    load_private_hmac_key,
    build_authenticated_runtime_inventory_provider,
    _receive_message,
    _encode_message,
    SpawnedRuntimeInventoryCollector,
)
from core.host_runtime_inventory_service import HostRuntimeInventoryUnixService
from core.sandbox_executor import SandboxExecutionProfile
from core.sandbox_policy import SandboxPolicy
from core.trusted_sbom_inventory import (
    DigestBoundSBOMVerifier, ReadOnlySBOMManifestStore,
    build_sbom_inventory_collector, sign_sbom_manifest,
)
from automation.agent_execution_spec import AgentExecutionSpec, ExecutionBudget

KEY = b"yuki-host-agent-test-key-material-at-least-32-bytes"
NOW = 1_800_000_000


def _spawn_test_collector(task_id, worker_id, container_id, image_ref, spec_id):
    """Module-level fixture required by multiprocessing's spawn start method."""
    if not all((task_id, worker_id, container_id, image_ref, spec_id)):
        raise ValueError("test execution identity must be complete")
    return {
        "runtime_versions": {"Python": "3.12.2"},
        "installed_dependencies": {"requests": "2.32.0"},
    }


def _spawn_slow_test_collector(*_args):
    time.sleep(2)
    return {"runtime_versions": {}, "installed_dependencies": {}}


def _spawn_failing_test_collector(*_args):
    raise RuntimeError("private test failure detail must not cross IPC")


def _spawn_pid_test_collector(*_args):
    return {
        "runtime_versions": {"collector_pid": str(os.getpid())},
        "installed_dependencies": {},
    }


class _SpawnGrandchildTestCollector:
    def __init__(self, marker_path):
        self.marker_path = marker_path

    def __call__(self, *_args):
        code = (
            "import pathlib,time; time.sleep(0.6); "
            "pathlib.Path(" + repr(self.marker_path) + ").write_text('escaped')"
        )
        child = subprocess.Popen([sys.executable, "-c", code], close_fds=True)
        return {
            "runtime_versions": {"grandchild_pid": str(child.pid)},
            "installed_dependencies": {},
        }



@unittest.skipUnless(hasattr(socket, "AF_UNIX") and hasattr(socket, "SO_PEERCRED"), "Linux Unix peer credentials required")
class UnixSocketRuntimeInventoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.socket_path = str(Path(self.directory.name) / "agent.sock")
        self.spec = AgentExecutionSpec(
            spec_id="ipc-spec", role="reviewer", instructions="Review safely.",
            capabilities=("coding",), budget=ExecutionBudget(
                max_runtime_seconds=30, max_memory_mb=128, max_tokens=100, max_steps=2,
            ),
        )
        self.profile = SandboxExecutionProfile(
            spec_id=self.spec.spec_id, image="python@sha256:" + "b" * 64,
            policy=SandboxPolicy(timeout_seconds=30, memory_mb=128, cpu_millis=250),
            command=("python", "--version"), workspace_resolver=lambda _: "/workspace",
        )

    def tearDown(self):
        self.directory.cleanup()

    def test_unix_socket_probe_and_host_agent_produce_verified_inventory(self):
        uid = os.getuid()
        agent = HostRuntimeInventoryAgent(
            source_id="host-agent-test", hmac_key=KEY, expected_client_uid=uid,
            clock=lambda: NOW,
            inventory_collector=lambda *_: {
                "runtime_versions": {"Python": "3.12.2"},
                "installed_dependencies": {"Requests": "2.32.0"},
            },
        )
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(self.socket_path)
        os.chmod(self.socket_path, 0o600)
        listener.listen(1)

        def serve():
            connection, _ = listener.accept()
            try:
                agent.handle_connection(connection)
            finally:
                connection.close()
                listener.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        probe = UnixSocketRuntimeInventoryProbe(
            socket_path=self.socket_path, expected_agent_uid=uid,
        )
        used = set()

        def consume(source, nonce, expiry):
            key = (source, nonce)
            if key in used:
                return False
            used.add(key)
            return True

        provider = AuthenticatedRuntimeInventoryProvider(
            probe=probe, consume_nonce=consume, hmac_key=KEY,
            source_id="host-agent-test", clock=lambda: NOW,
        )
        result = provider(
            "task-1", "worker-1", "a" * 64, {"Id": "a" * 64},
            self.spec, self.profile,
        )
        self.assertEqual(result["runtime_versions"], {"python": "3.12.2"})
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())

    def test_managed_service_handles_malformed_client_then_reconnects_and_shuts_down(self):
        uid = os.getuid()
        gid = os.getgid()
        agent = HostRuntimeInventoryAgent(
            source_id="host-agent-test", hmac_key=KEY, expected_client_uid=uid,
            clock=lambda: NOW,
            inventory_collector=lambda *_: {
                "runtime_versions": {"Python": "3.12.2"},
                "installed_dependencies": {"Requests": "2.32.0"},
            },
        )
        service = HostRuntimeInventoryUnixService(
            agent=agent, socket_path=self.socket_path,
            service_uid=uid, socket_gid=gid, socket_mode=0o600,
        )
        service.start()
        original_socket = os.stat(self.socket_path, follow_symlinks=False)
        competing = HostRuntimeInventoryUnixService(
            agent=agent, socket_path=self.socket_path,
            service_uid=uid, socket_gid=gid, socket_mode=0o600,
        )
        with self.assertRaises(RuntimeInventoryError):
            competing.start()
        still_original = os.stat(self.socket_path, follow_symlinks=False)
        self.assertEqual((still_original.st_dev, still_original.st_ino),
                         (original_socket.st_dev, original_socket.st_ino))
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            malformed = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            malformed.connect(self.socket_path)
            malformed.sendall(struct.pack("!I", 0xFFFFFFFF))
            malformed.close()

            probe = UnixSocketRuntimeInventoryProbe(
                socket_path=self.socket_path, expected_agent_uid=uid,
            )
            used = set()

            def consume(source, nonce, expiry):
                identity = (source, nonce)
                if identity in used:
                    return False
                used.add(identity)
                return True

            provider = AuthenticatedRuntimeInventoryProvider(
                probe=probe, consume_nonce=consume, hmac_key=KEY,
                source_id="host-agent-test", clock=lambda: NOW,
            )
            result = provider(
                "task-1", "worker-1", "a" * 64, {"Id": "a" * 64},
                self.spec, self.profile,
            )
            self.assertEqual(result["runtime_versions"], {"python": "3.12.2"})
        finally:
            service.close()
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertFalse(os.path.exists(self.socket_path))


    def test_service_shutdown_closes_active_client_connection(self):
        uid, gid = os.getuid(), os.getgid()
        entered = threading.Event()
        release = threading.Event()
        agent = HostRuntimeInventoryAgent(
            source_id="host-agent-test", hmac_key=KEY,
            expected_client_uid=uid,
            inventory_collector=lambda *_: {"runtime_versions": {}, "installed_dependencies": {}},
        )

        def blocked_handler(connection):
            entered.set()
            release.wait(timeout=2)
            try:
                connection.sendall(b"late-result")
            except OSError:
                pass

        agent.handle_connection = blocked_handler
        service = HostRuntimeInventoryUnixService(
            agent=agent, socket_path=self.socket_path,
            service_uid=uid, socket_gid=gid, socket_mode=0o600,
        )
        service.start()
        server = threading.Thread(target=service.serve_forever, daemon=True)
        server.start()
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            client.connect(self.socket_path)
            self.assertTrue(entered.wait(timeout=2))
            service.close()
            self.assertEqual(client.recv(64), b"")
            release.set()
            server.join(timeout=2)
            self.assertFalse(server.is_alive())
            self.assertFalse(os.path.exists(self.socket_path))
        finally:
            release.set()
            client.close()
            service.close()
            server.join(timeout=2)

    def test_ipc_json_decoder_rejects_duplicate_object_keys(self):
        receiver, sender = socket.socketpair()
        try:
            body = b'{"operation":"runtime_inventory.v1","operation":"runtime_inventory.v2"}'
            sender.sendall(struct.pack("!I", len(body)) + body)
            with self.assertRaisesRegex(RuntimeInventoryError, "invalid JSON"):
                _receive_message(receiver)
        finally:
            receiver.close()
            sender.close()

    def test_collector_timeout_discards_late_result_and_keeps_capacity_bounded(self):
        entered = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        def slow_collector(*_):
            entered.set()
            release.wait(timeout=2)
            finished.set()
            return {"runtime_versions": {}, "installed_dependencies": {}}
        agent = HostRuntimeInventoryAgent(
            source_id="host-agent-test", hmac_key=KEY,
            expected_client_uid=os.getuid(),
            inventory_collector=slow_collector,
            collector_timeout_seconds=0.1,
            max_concurrent_collectors=1,
        )
        args = ("task-1", "worker-1", "a" * 64, self.profile.image, self.spec.spec_id)
        try:
            with self.assertRaisesRegex(RuntimeInventoryError, "deadline"):
                agent._collect_inventory(*args)
            self.assertTrue(entered.is_set())
            with self.assertRaisesRegex(RuntimeInventoryError, "capacity"):
                agent._collect_inventory(*args)
        finally:
            release.set()
        self.assertTrue(finished.wait(timeout=2))
        self.assertTrue(agent._collector_slots.acquire(timeout=2))
        agent._collector_slots.release()
        result = agent._collect_inventory(*args)
        self.assertEqual(result, {"runtime_versions": {}, "installed_dependencies": {}})

    def test_collector_configuration_is_bounded(self):
        base = dict(
            source_id="host-agent-test", hmac_key=KEY,
            expected_client_uid=os.getuid(),
            inventory_collector=lambda *_: {"runtime_versions": {}, "installed_dependencies": {}},
        )
        with self.assertRaises(ValueError):
            HostRuntimeInventoryAgent(**base, collector_timeout_seconds=0)
        with self.assertRaises(ValueError):
            HostRuntimeInventoryAgent(**base, max_concurrent_collectors=9)

    def test_key_loader_requires_private_regular_file(self):
        key_path = Path(self.directory.name) / "agent.key"
        key_path.write_bytes(KEY)
        os.chmod(key_path, 0o600)
        self.assertEqual(load_private_hmac_key(str(key_path), expected_uid=os.getuid()), KEY)
        os.chmod(key_path, 0o640)
        with self.assertRaises(ValueError):
            load_private_hmac_key(str(key_path))

    def test_key_loader_rejects_symlinked_parent_directory(self):
        real_parent = Path(self.directory.name) / "real"
        real_parent.mkdir(mode=0o700)
        key_path = real_parent / "agent.key"
        key_path.write_bytes(KEY)
        os.chmod(key_path, 0o600)
        alias = Path(self.directory.name) / "alias"
        alias.symlink_to(real_parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            load_private_hmac_key(str(alias / "agent.key"), expected_uid=os.getuid())

    def test_key_loader_rejects_hardlinked_key_file(self):
        key_path = Path(self.directory.name) / "agent.key"
        key_path.write_bytes(KEY)
        os.chmod(key_path, 0o600)
        alias = Path(self.directory.name) / "agent-copy.key"
        os.link(key_path, alias)
        with self.assertRaises(ValueError):
            load_private_hmac_key(str(key_path), expected_uid=os.getuid())

    def test_managed_service_rejects_group_writable_socket_directory(self):
        uid, gid = os.getuid(), os.getgid()
        os.chmod(self.directory.name, 0o770)
        agent = HostRuntimeInventoryAgent(
            source_id="host-agent-test", hmac_key=KEY, expected_client_uid=uid,
            inventory_collector=lambda *_: {"runtime_versions": {}, "installed_dependencies": {}},
        )
        service = HostRuntimeInventoryUnixService(
            agent=agent, socket_path=self.socket_path,
            service_uid=uid, socket_gid=gid, socket_mode=0o600,
        )
        with self.assertRaises(RuntimeInventoryError):
            service.start()

    def test_key_loader_rejects_group_writable_parent_directory(self):
        parent = Path(self.directory.name) / "keys"
        parent.mkdir(mode=0o700)
        key_path = parent / "agent.key"
        key_path.write_bytes(KEY)
        os.chmod(key_path, 0o600)
        os.chmod(parent, 0o770)
        with self.assertRaises(ValueError):
            load_private_hmac_key(str(key_path), expected_uid=os.getuid())

    def test_probe_rejects_non_absolute_socket_path(self):
        with self.assertRaises(ValueError):
            UnixSocketRuntimeInventoryProbe(socket_path="relative.sock", expected_agent_uid=os.getuid())

    def test_composition_factory_wires_ipc_to_signed_provider_and_sqlite_replay(self):
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(self.socket_path)
        os.chmod(self.socket_path, 0o600)
        listener.listen(1)
        try:
            provider = build_authenticated_runtime_inventory_provider(
                socket_path=self.socket_path,
                expected_agent_uid=os.getuid(),
                hmac_key=KEY,
                source_id="host-agent-test",
                nonce_database_path=str(Path(self.directory.name) / "replay.sqlite3"),
            )
            self.assertTrue(callable(provider))
        finally:
            listener.close()


    def test_signed_sbom_flows_through_managed_agent_and_authenticated_ipc(self):
        publisher_key = b"separate-sbom-publisher-key-material-32-bytes"
        manifest = {
            "schema_version": 1,
            "image_ref": self.profile.image,
            "generated_at": NOW - 10,
            "expires_at": NOW + 300,
            "runtime_versions": {"Python": "3.12.2"},
            "installed_dependencies": {"Requests": "2.32.0"},
        }
        manifest["signature"] = sign_sbom_manifest(manifest, publisher_key)
        manifest_path = Path(self.directory.name) / "sbom"
        manifest_path.mkdir(mode=0o700)
        store = ReadOnlySBOMManifestStore(
            directory=str(manifest_path), expected_uid=os.getuid(),
        )
        sbom_file = manifest_path / store.filename_for(self.profile.image)
        import json
        sbom_file.write_text(json.dumps(manifest), encoding="ascii")
        os.chmod(sbom_file, 0o400)
        collector = build_sbom_inventory_collector(
            manifest_lookup=store,
            verifier=DigestBoundSBOMVerifier(
                publisher_key=publisher_key, clock=lambda: NOW,
            ),
        )
        uid, gid = os.getuid(), os.getgid()
        agent = HostRuntimeInventoryAgent(
            source_id="host-agent-test", hmac_key=KEY,
            expected_client_uid=uid, clock=lambda: NOW,
            inventory_collector=collector,
        )
        service = HostRuntimeInventoryUnixService(
            agent=agent, socket_path=self.socket_path,
            service_uid=uid, socket_gid=gid, socket_mode=0o600,
        )
        service.start()
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        used = set()

        def consume(source, nonce, expiry):
            identity = (source, nonce)
            if identity in used:
                return False
            used.add(identity)
            return True

        try:
            provider = AuthenticatedRuntimeInventoryProvider(
                probe=UnixSocketRuntimeInventoryProbe(
                    socket_path=self.socket_path, expected_agent_uid=uid,
                ),
                consume_nonce=consume, hmac_key=KEY,
                source_id="host-agent-test", clock=lambda: NOW,
            )
            result = provider(
                "task-1", "worker-1", "a" * 64,
                {"Id": "a" * 64}, self.spec, self.profile,
            )
            self.assertEqual(result, {
                "runtime_versions": {"python": "3.12.2"},
                "installed_dependencies": {"requests": "2.32.0"},
            })
        finally:
            service.close()
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())


    def test_shutdown_fence_discards_collector_result_before_signing(self):
        entered = threading.Event()
        release = threading.Event()
        failures = []
        agent = HostRuntimeInventoryAgent(
            source_id="host-agent-test", hmac_key=KEY,
            expected_client_uid=os.getuid(),
            inventory_collector=lambda *_: (
                entered.set(),
                release.wait(timeout=2),
                {"runtime_versions": {}, "installed_dependencies": {}},
            )[2],
            collector_timeout_seconds=1,
        )
        server, client = socket.socketpair()
        request = {
            "operation": "runtime_inventory.v1",
            "task_id": "task-1", "worker_id": "worker-1",
            "container_id": "a" * 64, "image_ref": self.profile.image,
            "spec_id": self.spec.spec_id,
        }

        def serve():
            try:
                agent.handle_connection(server)
            except Exception as exc:
                failures.append(exc)
            finally:
                server.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            client.sendall(_encode_message(request))
            self.assertTrue(entered.wait(timeout=2))
            agent.stop()
            release.set()
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertTrue(failures)
            self.assertRegex(str(failures[0]), "shutting down")
            self.assertEqual(client.recv(64), b"")
        finally:
            release.set()
            client.close()
            server.close()
            thread.join(timeout=2)


    def test_spawned_collector_rejects_non_picklable_closure_at_construction(self):
        captured = object()
        with self.assertRaisesRegex(TypeError, "spawn-picklable"):
            SpawnedRuntimeInventoryCollector(
                lambda *args: {"runtime_versions": {}, "installed_dependencies": captured}
            )

    def test_spawned_collector_returns_bounded_json_without_parent_key(self):
        collector = SpawnedRuntimeInventoryCollector(_spawn_test_collector, timeout_seconds=3)
        result = collector("task-1", "worker-1", "a" * 64, self.profile.image, self.spec.spec_id)
        self.assertEqual(result, {
            "runtime_versions": {"Python": "3.12.2"},
            "installed_dependencies": {"requests": "2.32.0"},
        })

    @unittest.skipUnless(os.name == "posix", "process identity check requires POSIX")
    def test_spawned_collector_runs_in_distinct_process_and_reaps_it(self):
        parent_pid = os.getpid()
        collector = SpawnedRuntimeInventoryCollector(
            _spawn_pid_test_collector, timeout_seconds=3,
        )
        result = collector("task-1", "worker-1", "a" * 64, self.profile.image, self.spec.spec_id)
        child_pid = int(result["runtime_versions"]["collector_pid"])
        self.assertNotEqual(child_pid, parent_pid)
        with self.assertRaises(ProcessLookupError):
            os.kill(child_pid, 0)

    def test_spawned_collector_kills_descendants_after_successful_result(self):
        marker = str(Path(self.directory.name) / "grandchild-survived")
        collector = SpawnedRuntimeInventoryCollector(
            _SpawnGrandchildTestCollector(marker), timeout_seconds=3,
        )
        result = collector("task-1", "worker-1", "a" * 64, self.profile.image, self.spec.spec_id)
        self.assertTrue(result["runtime_versions"]["grandchild_pid"].isdigit())
        time.sleep(0.8)
        self.assertFalse(Path(marker).exists(), "collector descendant escaped its process group")


    def test_spawned_collector_fails_closed_without_serializing_child_exception(self):
        collector = SpawnedRuntimeInventoryCollector(
            _spawn_failing_test_collector, timeout_seconds=3,
        )
        with self.assertRaisesRegex(RuntimeInventoryError, "without a result"):
            collector("task-1", "worker-1", "a" * 64, self.profile.image, self.spec.spec_id)

    def test_spawned_collector_kills_worker_after_deadline(self):
        collector = SpawnedRuntimeInventoryCollector(_spawn_slow_test_collector, timeout_seconds=0.2)
        with self.assertRaisesRegex(RuntimeInventoryError, "deadline"):
            collector("task-1", "worker-1", "a" * 64, self.profile.image, self.spec.spec_id)


if __name__ == "__main__":
    unittest.main()
