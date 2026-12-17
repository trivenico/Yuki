"""Runtime composition checks for owner/device capability authorization."""
import tempfile
import unittest
from pathlib import Path

from api.device_capabilities import AuthenticatedDeviceCapabilityAPI
from api.device_tasks import AuthenticatedDeviceTaskAPI
from api.runtime import build_conversation_runtime
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.device_capability_grants import DeviceCapabilityGrantStore
from core.device_pairing import DevicePairingService
from core.device_task_queue import DeviceTaskQueue
from core.inference_jobs import InferenceJobService
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol


class _NoApprovals:
    def authorize_tool(self, name):
        return False


def _loop():
    def model(**kwargs):
        return {"text": "ready", "tool_calls": {"tool_calls": []}}
    protocol = StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))
    return AgentExecutionLoop(model, protocol)


class DeviceCapabilityRuntimeTests(unittest.TestCase):
    def test_runtime_mounts_task_and_capability_apis_with_same_fail_closed_store(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            database = root / "devices.sqlite"
            pairing = DevicePairingService(database)
            grants = DeviceCapabilityGrantStore(database, pairing, allowed_capabilities=())
            queue = DeviceTaskQueue(database, pairing, capability_authorizer=grants)

            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth,
                agent_loop=_loop(),
                device_pairing=pairing,
                inference_jobs=InferenceJobService(database, pairing),
                device_task_queue=queue,
                device_capability_grants=grants,
            )
            try:
                self.assertIsInstance(runtime.app, AuthenticatedDeviceTaskAPI)
                self.assertIsInstance(runtime.app.app, AuthenticatedDeviceCapabilityAPI)
                self.assertIs(runtime.app.queue.capability_authorizer, grants)
                self.assertIs(runtime.app.app.grants, grants)
                self.assertEqual(grants.allowed_capabilities, frozenset())
            finally:
                runtime.close()

    def test_runtime_rejects_queue_using_a_different_authorizer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            database = root / "devices.sqlite"
            pairing = DevicePairingService(database)
            grants = DeviceCapabilityGrantStore(database, pairing)
            queue = DeviceTaskQueue(database, pairing)
            with self.assertRaisesRegex(ValueError, "must use the configured capability grant store"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth,
                    agent_loop=_loop(),
                    device_pairing=pairing,
                    inference_jobs=InferenceJobService(database, pairing),
                    device_task_queue=queue,
                    device_capability_grants=grants,
                )


if __name__ == "__main__":
    unittest.main()
