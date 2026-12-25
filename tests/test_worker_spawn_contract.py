"""Cross-platform spawn contract tests for descriptor-only worker bootstrap.

These tests prove that a module-level child entry point can receive the bounded
launch descriptor and return an authenticated readiness envelope under the
spawn start method. They do NOT claim to run WorkerSupervisor or execute
specialist tasks in an isolated production worker.
"""
from __future__ import annotations

import multiprocessing
import queue
import unittest

from automation.worker_ipc_protocol import WorkerIPCAuthenticator
from automation.worker_launch_descriptor import WorkerLaunchDescriptor


def _spawn_descriptor_probe(encoded_descriptor: bytes, key: bytes, output) -> None:
    """Module-level spawn target: parse only data and emit a signed ready probe."""
    descriptor = WorkerLaunchDescriptor.from_bytes(encoded_descriptor)
    sender = WorkerIPCAuthenticator(key, direction="child_to_parent")
    output.put(sender.encode(
        worker_id=descriptor.worker_id,
        instance_id=descriptor.instance_id,
        sequence=1,
        operation="ready",
        payload={"descriptor_digest": descriptor.digest()},
    ))


class WorkerSpawnContractTests(unittest.TestCase):
    def test_spawn_child_round_trips_descriptor_and_authenticated_readiness(self):
        descriptor = WorkerLaunchDescriptor(
            worker_id="spawn-contract-worker",
            instance_id="spawn-contract-instance",
            runtime_profile_id="trusted-test-profile",
            resource_profile_id="bounded-test-profile",
            specialist_ids=("research",),
            manifest_digests=(("research", "a" * 64),),
        )
        encoded = descriptor.to_bytes()
        key = b"spawn-contract-test-key-material-32-bytes"
        context = multiprocessing.get_context("spawn")
        output = context.Queue(maxsize=1)
        process = context.Process(
            target=_spawn_descriptor_probe,
            args=(encoded, key, output),
            name="yuki-spawn-contract-test",
        )
        started = False
        try:
            process.start()
            started = True
            process.join(10.0)
            if process.is_alive():
                process.terminate()
                process.join(2.0)
                if process.is_alive() and callable(getattr(process, "kill", None)):
                    process.kill()
                    process.join(2.0)
                self.fail("spawn child exceeded the bounded test deadline")
            self.assertEqual(process.exitcode, 0)
            try:
                envelope = output.get(timeout=2.0)
            except queue.Empty:
                self.fail("spawn child exited without an authenticated readiness envelope")
            receiver = WorkerIPCAuthenticator(
                key,
                direction="child_to_parent",
                expected_worker_id=descriptor.worker_id,
                expected_instance_id=descriptor.instance_id,
            )
            message = receiver.decode_and_accept(envelope)
            self.assertEqual(message.operation, "ready")
            self.assertEqual(
                message.payload,
                {"descriptor_digest": descriptor.digest()},
            )
        finally:
            if started and process.is_alive():
                process.terminate()
                process.join(2.0)
                if process.is_alive() and callable(getattr(process, "kill", None)):
                    process.kill()
                    process.join(2.0)
            output.close()
            output.join_thread()


if __name__ == "__main__":
    unittest.main()
