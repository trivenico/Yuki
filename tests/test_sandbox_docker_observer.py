import json
import unittest

from core.sandbox_docker_observer import (
    DockerObservationError,
    parse_container_id_listing,
    parse_exact_container_observations,
)


CONTAINER = "a" * 64
IMAGE_REFERENCE = "registry.example/yuki@sha256:" + "b" * 64
IMAGE_ID = "sha256:" + "c" * 64
LABELS = {
    "io.yuki.sandbox.attempt": "attempt-123",
    "io.yuki.sandbox.supervisor": "host-1",
}


def payload(**overrides):
    record = {
        "Id": CONTAINER,
        "Image": IMAGE_ID,
        "Config": {"Image": IMAGE_REFERENCE, "Labels": dict(LABELS)},
        "State": {"Running": True},
    }
    for key, value in overrides.items():
        if key == "Id" or key == "Image":
            record[key] = value
        elif key.startswith("Config."):
            record["Config"][key.split(".", 1)[1]] = value
        elif key.startswith("State."):
            record["State"][key.split(".", 1)[1]] = value
    return json.dumps([record])


class DockerObserverTests(unittest.TestCase):
    def observe(self, raw=None, ids=(CONTAINER,), labels=LABELS):
        return parse_exact_container_observations(
            raw if raw is not None else payload(),
            expected_container_ids=ids,
            expected_labels=labels,
            expected_image_reference=IMAGE_REFERENCE,
            expected_image_id=IMAGE_ID,
        )

    def test_parses_full_container_id_listing(self):
        second = "d" * 64
        self.assertEqual(
            parse_container_id_listing(CONTAINER + "\\n" + second + "\\n"),
            tuple(sorted((CONTAINER, second))),
        )

    def test_rejects_short_duplicate_and_oversized_ids(self):
        with self.assertRaisesRegex(DockerObservationError, "container_id_invalid"):
            parse_container_id_listing("abcdef123456\\n")
        with self.assertRaisesRegex(DockerObservationError, "container_id_invalid"):
            parse_container_id_listing(CONTAINER + "\\n" + CONTAINER + "\\n")
        with self.assertRaisesRegex(DockerObservationError, "container_limit_exceeded"):
            parse_container_id_listing("\\n".join([CONTAINER, "d" * 64]), max_containers=1)

    def test_rejects_empty_listing(self):
        with self.assertRaisesRegex(DockerObservationError, "listing_empty"):
            parse_container_id_listing("\\n")

    def test_accepts_exact_container_labels_and_independent_image_pin(self):
        result = self.observe()
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].container_id, CONTAINER)
        self.assertEqual(result[0].image_id, IMAGE_ID)
        self.assertTrue(result[0].running)

    def test_rejects_container_substitution_and_label_mismatch(self):
        with self.assertRaisesRegex(DockerObservationError, "identity_set_mismatch"):
            self.observe(payload(Id="d" * 64))
        wrong_labels = dict(LABELS, **{"io.yuki.sandbox.attempt": "other-attempt"})
        with self.assertRaisesRegex(DockerObservationError, "label_mismatch"):
            self.observe(labels=wrong_labels)

    def test_rejects_configured_image_and_content_image_mismatch(self):
        with self.assertRaisesRegex(DockerObservationError, "image_reference_mismatch"):
            self.observe(payload(**{"Config.Image": "registry.example/yuki:latest"}))
        with self.assertRaisesRegex(DockerObservationError, "image_id_mismatch"):
            self.observe(payload(Image="sha256:" + "e" * 64))

    def test_rejects_duplicate_json_keys_and_oversized_payload(self):
        duplicate = '[{"Id":"' + CONTAINER + '","Id":"' + CONTAINER + '"}]'
        with self.assertRaisesRegex(DockerObservationError, "invalid_json"):
            self.observe(duplicate)
        with self.assertRaisesRegex(DockerObservationError, "payload_size_invalid"):
            self.observe(" " * (256 * 1024 + 1))

    def test_rejects_record_count_and_running_type_mismatch(self):
        with self.assertRaisesRegex(DockerObservationError, "record_count_mismatch"):
            self.observe("[]")
        with self.assertRaisesRegex(DockerObservationError, "running_state_invalid"):
            self.observe(payload(**{"State.Running": 1}))

    def test_rejects_invalid_expected_identity_inputs(self):
        with self.assertRaisesRegex(DockerObservationError, "image_id_invalid"):
            parse_exact_container_observations(
                payload(), expected_container_ids=(CONTAINER,), expected_labels=LABELS,
                expected_image_reference=IMAGE_REFERENCE, expected_image_id="latest",
            )
        with self.assertRaisesRegex(DockerObservationError, "expected_ids_duplicate"):
            parse_exact_container_observations(
                payload(), expected_container_ids=(CONTAINER, CONTAINER), expected_labels=LABELS,
                expected_image_reference=IMAGE_REFERENCE, expected_image_id=IMAGE_ID,
            )


if __name__ == "__main__":
    unittest.main()
