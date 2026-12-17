import tempfile
import unittest
from pathlib import Path

from api.device_tasks import AuthenticatedDeviceTaskAPI
from api.runtime import build_conversation_runtime
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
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
    return AgentExecutionLoop(model, StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals())))


class DeviceTaskRuntimeCompositionTests(unittest.TestCase):
    def test_authenticated_task_api_is_composed_around_shared_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            database = root / "devices.sqlite"
            pairing = DevicePairingService(database)
            queue = DeviceTaskQueue(database, pairing)
            runtime = build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": directory},
                auth_service=auth,
                agent_loop=_loop(),
                device_pairing=pairing,
                inference_jobs=InferenceJobService(database, pairing),
                device_task_queue=queue,
            )
            self.assertIsInstance(runtime.app, AuthenticatedDeviceTaskAPI)
            self.assertIs(runtime.app.queue, queue)
            runtime.close()

    def test_queue_cannot_be_composed_without_same_pairing_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
            pairing_a = DevicePairingService(root / "a.sqlite")
            pairing_b = DevicePairingService(root / "b.sqlite")
            queue = DeviceTaskQueue(root / "b.sqlite", pairing_b)
            with self.assertRaisesRegex(ValueError, "configured device pairing"):
                build_conversation_runtime(
                    {"storage_backend": "sqlite", "workspace": directory},
                    auth_service=auth,
                    agent_loop=_loop(),
                    device_pairing=pairing_a,
                    inference_jobs=InferenceJobService(root / "a.sqlite", pairing_a),
                    device_task_queue=queue,
                )


if __name__ == "__main__":
    unittest.main()
