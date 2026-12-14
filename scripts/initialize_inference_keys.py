"""Explicit one-time bootstrap for Yuki inference payload encryption keys.

Run as the same OS user that will run the Yuki API:
    python scripts/initialize_inference_keys.py
"""
from __future__ import annotations
from core.oauth_os_key_provider import OSKeyringOAuthKeyProvider


def main() -> int:
    provider = OSKeyringOAuthKeyProvider(service_name="yuki")
    provider.initialize()
    key_id, _key = provider.current_key()
    print(f"Inference payload encryption key store initialized ({key_id}).")
    print("Keep the OS credential store and its backups available; losing keys makes encrypted payloads unreadable.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
