"""Strict read-only Docker container identity reconciliation.

This module parses bounded daemon responses. It does not authenticate the
Docker daemon, launch/stop containers, or authorize workload execution.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any

_MAX_RESPONSE_BYTES = 256 * 1024
_CONTAINER_ID = re.compile(r"^[a-f0-9]{64}$")
_IMAGE_ID = re.compile(r"^sha256:[a-f0-9]{64}$")
_IMAGE_REFERENCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:+-]{0,200}@sha256:[a-f0-9]{64}$")
_LABEL_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}$")


class DockerObservationError(ValueError):
    """A runtime response cannot be safely correlated to the expected attempt."""


@dataclass(frozen=True, slots=True)
class DockerContainerIdentity:
    container_id: str
    image_reference: str
    image_id: str
    labels: tuple[tuple[str, str], ...]
    running: bool


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _decode_bounded(payload: str | bytes) -> Any:
    if type(payload) is str:
        try:
            raw = payload.encode("utf-8", errors="strict")
        except UnicodeError:
            raise DockerObservationError("docker_observation_invalid_unicode") from None
    elif type(payload) is bytes:
        raw = payload
    else:
        raise DockerObservationError("docker_observation_payload_type_invalid")
    if not raw or len(raw) > _MAX_RESPONSE_BYTES:
        raise DockerObservationError("docker_observation_payload_size_invalid")
    try:
        return json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeError, ValueError):
        raise DockerObservationError("docker_observation_invalid_json") from None


def parse_container_id_listing(
    payload: str | bytes, *, max_containers: int = 128,
) -> tuple[str, ...]:
    """Parse Docker's quiet container listing; only full immutable IDs accepted."""
    if type(max_containers) is not int or not 1 <= max_containers <= 1024:
        raise DockerObservationError("docker_observation_container_limit_invalid")
    if type(payload) is bytes:
        try:
            text = payload.decode("utf-8", errors="strict")
        except UnicodeError:
            raise DockerObservationError("docker_observation_listing_invalid_unicode") from None
    elif type(payload) is str:
        text = payload
    else:
        raise DockerObservationError("docker_observation_listing_type_invalid")
    try:
        encoded_size = len(text.encode("utf-8", errors="strict"))
    except UnicodeError:
        raise DockerObservationError("docker_observation_listing_invalid_unicode") from None
    if not text or encoded_size > _MAX_RESPONSE_BYTES:
        raise DockerObservationError("docker_observation_listing_size_invalid")
    ids: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        value = line.strip()
        if not value:
            continue
        if not _CONTAINER_ID.fullmatch(value) or value in seen:
            raise DockerObservationError("docker_observation_container_id_invalid")
        seen.add(value)
        ids.append(value)
        if len(ids) > max_containers:
            raise DockerObservationError("docker_observation_container_limit_exceeded")
    if not ids:
        raise DockerObservationError("docker_observation_listing_empty")
    return tuple(sorted(ids))


def parse_exact_container_observations(
    payload: str | bytes,
    *,
    expected_container_ids: tuple[str, ...],
    expected_labels: dict[str, str],
    expected_image_reference: str,
    expected_image_id: str,
    max_containers: int = 128,
) -> tuple[DockerContainerIdentity, ...]:
    """Require exact IDs, host-owned labels, and a separately provisioned image pin.

    expected_image_id must come from trusted host provisioning, not this response.
    The daemon-reported image ID is only compared with that independent pin.
    """
    if type(max_containers) is not int or not 1 <= max_containers <= 128:
        raise DockerObservationError("docker_observation_container_limit_invalid")
    if type(expected_container_ids) is not tuple or len(expected_container_ids) > max_containers:
        raise DockerObservationError("docker_observation_expected_ids_invalid")
    if any(type(item) is not str or not _CONTAINER_ID.fullmatch(item) for item in expected_container_ids):
        raise DockerObservationError("docker_observation_expected_id_invalid")
    if len(set(expected_container_ids)) != len(expected_container_ids):
        raise DockerObservationError("docker_observation_expected_ids_duplicate")
    if type(expected_labels) is not dict or not 1 <= len(expected_labels) <= 16:
        raise DockerObservationError("docker_observation_expected_labels_invalid")
    for key, value in expected_labels.items():
        if (type(key) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,127}", key)
                or type(value) is not str or not _LABEL_VALUE.fullmatch(value)):
            raise DockerObservationError("docker_observation_expected_label_invalid")
    if type(expected_image_reference) is not str or not _IMAGE_REFERENCE.fullmatch(expected_image_reference):
        raise DockerObservationError("docker_observation_image_reference_invalid")
    if type(expected_image_id) is not str or not _IMAGE_ID.fullmatch(expected_image_id):
        raise DockerObservationError("docker_observation_image_id_invalid")

    records = _decode_bounded(payload)
    if type(records) is not list or len(records) != len(expected_container_ids):
        raise DockerObservationError("docker_observation_record_count_mismatch")
    by_id: dict[str, DockerContainerIdentity] = {}
    for record in records:
        if type(record) is not dict:
            raise DockerObservationError("docker_observation_record_invalid")
        container_id = record.get("Id")
        config = record.get("Config")
        state = record.get("State")
        if type(container_id) is not str or not _CONTAINER_ID.fullmatch(container_id):
            raise DockerObservationError("docker_observation_container_id_invalid")
        if container_id in by_id:
            raise DockerObservationError("docker_observation_duplicate_container")
        if type(config) is not dict or type(state) is not dict:
            raise DockerObservationError("docker_observation_record_shape_invalid")
        labels = config.get("Labels")
        if type(labels) is not dict:
            raise DockerObservationError("docker_observation_labels_invalid")
        for key, expected in expected_labels.items():
            if labels.get(key) != expected:
                raise DockerObservationError("docker_observation_label_mismatch")
        image_reference = config.get("Image")
        image_id = record.get("Image")
        running = state.get("Running")
        if image_reference != expected_image_reference:
            raise DockerObservationError("docker_observation_image_reference_mismatch")
        if type(image_id) is not str or image_id != expected_image_id or not _IMAGE_ID.fullmatch(image_id):
            raise DockerObservationError("docker_observation_image_id_mismatch")
        if type(running) is not bool:
            raise DockerObservationError("docker_observation_running_state_invalid")
        by_id[container_id] = DockerContainerIdentity(
            container_id=container_id,
            image_reference=image_reference,
            image_id=image_id,
            labels=tuple(sorted((key, value) for key, value in labels.items()
                                if type(key) is str and type(value) is str)),
            running=running,
        )
    if set(by_id) != set(expected_container_ids):
        raise DockerObservationError("docker_observation_identity_set_mismatch")
    return tuple(by_id[key] for key in sorted(by_id))
