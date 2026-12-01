"""Real-Docker smoke test for the gate's private host socket permission contract.

Run only on Linux with a rootful Docker daemon and no user-namespace remapping.
This verifies filesystem access and SO_PEERCRED; it is not execution attestation.
"""
from __future__ import annotations

import os
import socket
import subprocess
import tempfile
from pathlib import Path


IMAGE = "yuki-execution-gate:ci"
SOCKET_DIRECTORY = "/run/yuki-gate"
SOCKET_NAME = "authorization.sock"


def main() -> None:
    if not hasattr(socket, "SO_PEERCRED") or not hasattr(os, "getuid"):
        raise SystemExit("Linux SO_PEERCRED and POSIX UID support are required")
    uid, gid = os.getuid(), os.getgid()
    if uid == 0:
        raise SystemExit("run this smoke test as the non-root CI service user")

    with tempfile.TemporaryDirectory(prefix="yuki-gate-socket-") as temporary:
        directory = Path(temporary)
        directory.chmod(0o700)
        socket_path = directory / SOCKET_NAME
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        process = None
        try:
            listener.bind(str(socket_path))
            os.chmod(socket_path, 0o600)
            listener.listen(1)
            listener.settimeout(15)

            client = (
                "import socket,sys; "
                "s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); "
                f"s.connect('{SOCKET_DIRECTORY}/{SOCKET_NAME}'); "
                "s.sendall(b'yuki-gate-peer-check'); s.close()"
            )
            command = [
                "docker", "run", "--rm", "--network", "none", "--read-only",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                "--user", f"{uid}:{gid}",
                "--mount", f"type=bind,src={directory},dst={SOCKET_DIRECTORY},readonly",
                "--entrypoint", "python", IMAGE, "-c", client,
            ]
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            connection, _ = listener.accept()
            with connection:
                if not hasattr(socket, "SO_PEERCRED"):
                    raise AssertionError("SO_PEERCRED unavailable")
                peer_pid, peer_uid, _peer_gid = __import__("struct").unpack(
                    "3i",
                    connection.getsockopt(
                        socket.SOL_SOCKET, socket.SO_PEERCRED,
                        __import__("struct").calcsize("3i"),
                    ),
                )
                payload = connection.recv(128)
            stdout, stderr = process.communicate(timeout=15)
            if process.returncode != 0:
                raise AssertionError(f"container client failed: {stderr or stdout}")
            if peer_pid <= 0 or peer_uid != uid:
                raise AssertionError(
                    f"unexpected socket peer credentials pid={peer_pid} uid={peer_uid}; expected uid={uid}"
                )
            if payload != b"yuki-gate-peer-check":
                raise AssertionError(f"unexpected socket payload: {payload!r}")
            print(f"PASS: private bind mount and SO_PEERCRED uid={peer_uid}, pid={peer_pid}")
        finally:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            listener.close()


if __name__ == "__main__":
    main()
