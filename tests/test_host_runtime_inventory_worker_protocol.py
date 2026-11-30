import struct
import unittest

from core.host_runtime_inventory import RuntimeInventoryError
from core.host_runtime_inventory_worker_protocol import (
    MAX_FRAME_BYTES,
    decode_frame,
    decode_response,
    encode_request,
    encode_response,
)


class HostRuntimeInventoryWorkerProtocolTests(unittest.TestCase):
    def setUp(self):
        self.request_id = "A" * 32
        self.container_id = "a" * 64
        self.image_ref = "python@sha256:" + "b" * 64

    def test_encodes_exact_digest_pinned_request(self):
        frame = encode_request(
            request_id=self.request_id, task_id="task-1", worker_id="worker-1",
            container_id=self.container_id, image_ref=self.image_ref, spec_id="spec-1",
        )
        value = decode_frame(frame)
        self.assertEqual(value["operation"], "runtime_inventory.collect.v1")
        self.assertEqual(value["request_id"], self.request_id)
        self.assertEqual(set(value), {
            "operation", "request_id", "task_id", "worker_id",
            "container_id", "image_ref", "spec_id",
        })

    def test_rejects_unpinned_image_reference(self):
        with self.assertRaises(RuntimeInventoryError):
            encode_request(
                request_id=self.request_id, task_id="task-1", worker_id="worker-1",
                container_id=self.container_id, image_ref="python:latest", spec_id="spec-1",
            )

    def test_rejects_image_reference_with_multiple_at_signs(self):
        with self.assertRaises(RuntimeInventoryError):
            encode_request(
                request_id=self.request_id, task_id="task-1", worker_id="worker-1",
                container_id=self.container_id,
                image_ref="python@tag@sha256:" + "b" * 64, spec_id="spec-1",
            )

    def test_rejects_control_characters_in_request_identity(self):
        with self.assertRaises(RuntimeInventoryError):
            encode_request(
                request_id=self.request_id, task_id="task-1\\nforged", worker_id="worker-1",
                container_id=self.container_id, image_ref=self.image_ref, spec_id="spec-1",
            )

    def test_round_trips_correlated_inventory_response(self):
        frame = encode_response(
            request_id=self.request_id,
            runtime_versions={"python": "3.12.3"},
            installed_dependencies={"requests": "2.32.3"},
        )
        self.assertEqual(decode_response(frame, expected_request_id=self.request_id), {
            "runtime_versions": {"python": "3.12.3"},
            "installed_dependencies": {"requests": "2.32.3"},
        })

    def test_rejects_stale_response_request_id(self):
        frame = encode_response(
            request_id="B" * 32,
            runtime_versions={},
            installed_dependencies={},
        )
        with self.assertRaises(RuntimeInventoryError):
            decode_response(frame, expected_request_id=self.request_id)

    def test_rejects_extra_response_fields(self):
        frame = encode_response(
            request_id=self.request_id, runtime_versions={}, installed_dependencies={},
        )
        body = decode_frame(frame)
        body["unexpected"] = True
        raw = __import__("json").dumps(body, separators=(",", ":"), sort_keys=True).encode("ascii")
        frame = struct.pack("!I", len(raw)) + raw
        with self.assertRaises(RuntimeInventoryError):
            decode_response(frame, expected_request_id=self.request_id)

    def test_rejects_duplicate_json_keys(self):
        raw = b'{"operation":"runtime_inventory.result.v1","operation":"bad"}'
        frame = struct.pack("!I", len(raw)) + raw
        with self.assertRaises(RuntimeInventoryError):
            decode_frame(frame)

    def test_rejects_trailing_bytes_and_oversized_frames(self):
        frame = encode_response(
            request_id=self.request_id, runtime_versions={}, installed_dependencies={},
        )
        with self.assertRaises(RuntimeInventoryError):
            decode_frame(frame + b"x")
        with self.assertRaises(RuntimeInventoryError):
            decode_frame(struct.pack("!I", MAX_FRAME_BYTES + 1) + b"x" * (MAX_FRAME_BYTES + 1))


if __name__ == "__main__":
    unittest.main()
