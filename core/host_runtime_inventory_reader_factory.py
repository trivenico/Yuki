"""Reader-only SBOM/live-runtime collector factory.

This module loads the dedicated SBOM publisher verification key, never the
host-agent evidence-signing key. Its returned callable is spawn-picklable.
"""
from __future__ import annotations

import importlib
import os

from core.host_runtime_inventory_ipc import load_private_hmac_key
from core.trusted_sbom_inventory import (
    DigestBoundSBOMVerifier,
    ReadOnlySBOMManifestStore,
    build_sbom_inventory_collector,
    build_sbom_runtime_inventory_collector,
)


class EnvironmentConfiguredReaderCollector:
    """Reconstruct trusted read-only inputs inside each isolated worker child."""

    def __call__(
        self, task_id: str, worker_id: str, container_id: str,
        image_ref: str, spec_id: str,
    ):
        try:
            uid_text = os.environ["YUKI_INVENTORY_READER_SERVICE_UID"]
            if not uid_text.isascii() or not uid_text.isdigit():
                raise ValueError
            reader_uid = int(uid_text)
            manifest_directory = os.environ["YUKI_INVENTORY_READER_SBOM_DIRECTORY"]
            publisher_key_path = os.environ["YUKI_INVENTORY_READER_SBOM_KEY_FILE"]
            observer_ref = os.environ["YUKI_INVENTORY_READER_RUNTIME_OBSERVER"]
        except (KeyError, ValueError) as exc:
            raise RuntimeError("reader SBOM/runtime configuration is incomplete.") from exc
        if os.geteuid() != reader_uid:
            raise RuntimeError("reader collector child UID does not match configured reader UID.")

        publisher_key = load_private_hmac_key(
            publisher_key_path, expected_uid=reader_uid,
        )
        manifest_store = ReadOnlySBOMManifestStore(
            directory=manifest_directory, expected_uid=reader_uid,
        )
        verifier = DigestBoundSBOMVerifier(publisher_key=publisher_key)
        sbom_collector = build_sbom_inventory_collector(
            manifest_lookup=manifest_store, verifier=verifier,
        )
        module_name, separator, attribute = observer_ref.partition(":")
        if not separator or not module_name or not attribute:
            raise RuntimeError("reader runtime observer must use trusted module:callable syntax.")
        module = importlib.import_module(module_name)
        observer_factory = getattr(module, attribute, None)
        if not callable(observer_factory):
            raise RuntimeError("configured reader runtime observer factory is not callable.")
        observer = observer_factory()
        if not callable(observer):
            raise RuntimeError("reader runtime observer factory returned a non-callable observer.")
        collector = build_sbom_runtime_inventory_collector(
            sbom_collector=sbom_collector, runtime_observer=observer,
        )
        return collector(task_id, worker_id, container_id, image_ref, spec_id)


def build_collector():
    """Return a spawn-picklable reader collector with no agent signing key."""
    return EnvironmentConfiguredReaderCollector()
