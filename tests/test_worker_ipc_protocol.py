import json
import unittest

from automation.worker_ipc_protocol import (
    WorkerIPCAuthenticator,
    WorkerIPCError,
)


class WorkerIPCProtocolTests(unittest.TestCase):
    def setUp(self):
        self.key = b"k" * 32
        self.sender = WorkerIPCAuthenticator(self.key, direction="child_to_parent")
        self.receiver = WorkerIPCAuthenticator(self.key, direction="child_to_parent")

    def encode(self, sequence=1, **overrides):
        values = {
            "worker_id": "worker-01",
            "instance_id": "instance-01",
            "sequence": sequence,
            "operation": "heartbeat",
            "payload": {"healthy": True},
        }
        values.update(overrides)
        return self.sender.encode(**values)

    def test_authenticated_round_trip(self):
        message = self.receiver.decode_and_accept(self.encode())
        self.assertEqual(message.worker_id, "worker-01")
        self.assertEqual(message.instance_id, "instance-01")
        self.assertEqual(message.sequence, 1)
        self.assertEqual(message.operation, "heartbeat")
        self.assertEqual(message.payload, {"healthy": True})

    def test_rejects_tampered_payload(self):
        encoded = self.encode()
        value = json.loads(encoded)
        value["payload"]["healthy"] = False
        with self.assertRaisesRegex(WorkerIPCError, "message_authentication_failed"):
            self.receiver.decode_and_accept(json.dumps(value).encode())

    def test_rejects_replay_and_out_of_order_sequences(self):
        first = self.encode(sequence=3)
        self.receiver.decode_and_accept(first)
        for repeated in (first, self.encode(sequence=2)):
            with self.assertRaisesRegex(WorkerIPCError, "message_replayed_or_out_of_order"):
                self.receiver.decode_and_accept(repeated)

    def test_sequence_state_is_scoped_to_child_instance(self):
        self.receiver.decode_and_accept(self.encode(sequence=2))
        other = self.encode(sequence=1, instance_id="instance-02")
        self.assertEqual(self.receiver.decode_and_accept(other).sequence, 1)

    def test_rejects_non_json_python_values_and_non_string_keys(self):
        for payload in (
            {"bad": {1: "non-string key"}},
            {"bad": ("tuple", "is not a JSON array")},
            {"bad": object()},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(WorkerIPCError):
                    self.encode(payload=payload)

    def test_rejects_lone_surrogates_in_payload_values_and_keys(self):
        for payload in (
            {"bad": "\ud800"},
            {"\udfff": "bad"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(
                    WorkerIPCError, "message_payload_unicode_invalid",
                ):
                    self.encode(payload=payload)

    def test_rejects_escaped_lone_surrogates_from_untrusted_wire(self):
        raw = (
            b'{"protocol_version":1,"worker_id":"worker-01",'
            b'"instance_id":"instance-01","sequence":1,'
            b'"direction":"child_to_parent","operation":"heartbeat",'
            b'"payload":{"bad":"\\ud800"},"mac":"' + b"0" * 64 + b'"}'
        )
        with self.assertRaisesRegex(
            WorkerIPCError, "message_payload_unicode_invalid",
        ):
            self.receiver.decode_and_accept(raw)

    def test_rejects_excessively_deep_payloads(self):
        payload = {}
        current = payload
        for _ in range(34):
            child = {}
            current["nested"] = child
            current = child
        with self.assertRaisesRegex(WorkerIPCError, "message_payload_complexity_exceeded"):
            self.encode(payload=payload)

    def test_rejects_reflected_messages_from_the_other_direction(self):
        parent_channel = WorkerIPCAuthenticator(
            self.key, direction="parent_to_child",
        )
        reflected = parent_channel.encode(
            worker_id="worker-01", instance_id="instance-01", sequence=1,
            operation="tool_request", payload={"tool": "read"},
        )
        with self.assertRaisesRegex(WorkerIPCError, "message_direction_invalid"):
            self.receiver.decode_and_accept(reflected)

    def test_exact_child_identity_pin_rejects_other_worker_or_instance(self):
        pinned = WorkerIPCAuthenticator(
            self.key, direction="child_to_parent",
            expected_worker_id="worker-01", expected_instance_id="instance-01",
        )
        self.assertEqual(pinned.decode_and_accept(self.encode()).worker_id, "worker-01")
        for values in (
            {"worker_id": "worker-02", "instance_id": "instance-01"},
            {"worker_id": "worker-01", "instance_id": "instance-02"},
        ):
            with self.subTest(values=values):
                with self.assertRaisesRegex(
                    WorkerIPCError, "message_peer_identity_mismatch",
                ):
                    pinned.decode_and_accept(self.encode(**values))

    def test_expected_child_identity_must_be_configured_as_a_pair(self):
        with self.assertRaisesRegex(
            ValueError, "worker_ipc_expected_identity_incomplete",
        ):
            WorkerIPCAuthenticator(
                self.key, direction="child_to_parent",
                expected_worker_id="worker-01",
            )

    def test_rejects_wrong_key(self):
        wrong_receiver = WorkerIPCAuthenticator(b"x" * 32, direction="child_to_parent")
        with self.assertRaisesRegex(WorkerIPCError, "message_authentication_failed"):
            wrong_receiver.decode_and_accept(self.encode())

    def test_rejects_unknown_operation_and_boolean_sequence(self):
        with self.assertRaisesRegex(WorkerIPCError, "message_operation_invalid"):
            self.encode(operation="execute_shell")
        with self.assertRaisesRegex(WorkerIPCError, "message_sequence_invalid"):
            self.encode(sequence=True)

    def test_rejects_duplicate_keys_and_non_finite_constants(self):
        duplicate = (
            b'{"protocol_version":1,"worker_id":"worker-01",'
            b'"worker_id":"other","instance_id":"instance-01","sequence":1,'
            b'"operation":"heartbeat","payload":{},"mac":"' + b"0" * 64 + b'"}'
        )
        with self.assertRaisesRegex(WorkerIPCError, "message_duplicate_key"):
            self.receiver.decode_and_accept(duplicate)
        with self.assertRaisesRegex(WorkerIPCError, "message_constant_invalid"):
            self.receiver.decode_and_accept(b'{"value":NaN}')

    def test_rejects_oversized_and_invalid_utf8_messages(self):
        with self.assertRaisesRegex(WorkerIPCError, "message_too_large"):
            self.receiver.decode_and_accept(b" " * 65_537)
        with self.assertRaisesRegex(WorkerIPCError, "message_too_large"):
            self.receiver.decode_and_accept(bytearray(65_537))
        with self.assertRaisesRegex(WorkerIPCError, "message_json_invalid"):
            self.receiver.decode_and_accept(b"\xff")

    def test_forget_instance_only_after_host_reaps_child(self):
        self.receiver.decode_and_accept(self.encode())
        self.assertTrue(self.receiver.forget_instance(
            worker_id="worker-01", instance_id="instance-01",
        ))
        self.assertFalse(self.receiver.forget_instance(
            worker_id="worker-01", instance_id="instance-01",
        ))
        self.assertEqual(self.receiver.decode_and_accept(self.encode()).sequence, 1)

    def test_requires_strong_key_and_bounds_instance_tracking(self):
        with self.assertRaisesRegex(ValueError, "worker_ipc_key_too_short"):
            WorkerIPCAuthenticator(b"short", direction="child_to_parent")
        receiver = WorkerIPCAuthenticator(self.key, direction="child_to_parent", max_instances=1)
        receiver.decode_and_accept(self.encode())
        other = self.encode(sequence=1, instance_id="instance-02")
        with self.assertRaisesRegex(WorkerIPCError, "message_instance_capacity_exceeded"):
            receiver.decode_and_accept(other)


if __name__ == "__main__":
    unittest.main()
