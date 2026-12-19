"""Testable desktop companion controller; deliberately independent of Qt."""
from __future__ import annotations

import uuid
from pathlib import Path

from ui.desktop.backup import create_encrypted_backup, restore_encrypted_backup
from core.portable_paths import desktop_data_root
from ui.desktop.migration import migrate_data, preview_migration

from companion.application import CompanionApplicationService
from automation.event_inbox import EventInboxStore
from ui.desktop.auth import DesktopSessionManager
from ui.desktop.bootstrap import AuthenticatedDesktopIdentity
from ui.desktop.remote import RemoteYukiOwnerClient
from ui.desktop.remote_credentials import RemoteDeviceCredentialStore


class DesktopCompanionController:
    """Bind one authenticated local session to the shared companion service."""

    def __init__(
        self,
        application: CompanionApplicationService,
        identity: AuthenticatedDesktopIdentity,
        sessions: DesktopSessionManager,
        *, workspace_path: Path | None = None, worker_supervisor=None,
        event_inbox_store: EventInboxStore | None = None,
        remote_device_store: RemoteDeviceCredentialStore | None = None,
        remote_owner_client: RemoteYukiOwnerClient | None = None,
        remote_worker_supervisor=None,
    ) -> None:
        if not isinstance(application, CompanionApplicationService):
            raise TypeError("application must be a CompanionApplicationService.")
        if not isinstance(identity, AuthenticatedDesktopIdentity):
            raise TypeError("identity must be an authenticated desktop identity.")
        if not isinstance(sessions, DesktopSessionManager):
            raise TypeError("sessions must be a DesktopSessionManager.")
        current = sessions.current_identity()
        if current != identity:
            raise PermissionError("The desktop session is no longer authenticated.")
        self.application = application
        self.identity = identity
        self.sessions = sessions
        if worker_supervisor is not None and not callable(getattr(worker_supervisor, "run_cycle", None)):
            raise TypeError("worker_supervisor must expose run_cycle().")
        self.worker_supervisor = worker_supervisor
        if event_inbox_store is not None and not isinstance(event_inbox_store, EventInboxStore):
            raise TypeError("event_inbox_store must be an EventInboxStore.")
        self.event_inbox_store = event_inbox_store
        if remote_device_store is not None and not isinstance(remote_device_store, RemoteDeviceCredentialStore):
            raise TypeError("remote_device_store must be a RemoteDeviceCredentialStore.")
        self.remote_device_store = remote_device_store or RemoteDeviceCredentialStore(
            identity.actor_id, sessions.keyring,
        )
        if remote_owner_client is not None and not isinstance(remote_owner_client, RemoteYukiOwnerClient):
            raise TypeError("remote_owner_client must be a RemoteYukiOwnerClient.")
        self.remote_owner_client: RemoteYukiOwnerClient | None = remote_owner_client
        if remote_worker_supervisor is not None and not callable(getattr(remote_worker_supervisor, "start", None)):
            raise TypeError("remote_worker_supervisor must expose start().")
        self.remote_worker_supervisor = remote_worker_supervisor
        self._remote_worker_device_id: str | None = None
        if worker_supervisor is not None:
            worker = getattr(worker_supervisor, "worker", None)
            if worker is None or not hasattr(worker, "owner_id_provider"):
                raise TypeError("desktop worker must support session-bound owner resolution.")
            if worker.claim_owner_id is not None and worker.claim_owner_id != identity.actor_id:
                raise ValueError("desktop worker claim owner does not match the authenticated identity.")
            worker.claim_owner_id = None
            worker.owner_id_provider = self._worker_owner_id
        self.workspace_path = Path(workspace_path).expanduser().resolve() if workspace_path is not None else None

    def respond(self, message: str) -> str:
        if self.sessions.current_identity() != self.identity:
            raise PermissionError("The desktop session expired. Sign in again.")
        return self.application.respond(message).message

    def set_memory_context(self, enabled: bool) -> None:
        if self.sessions.current_identity() != self.identity:
            raise PermissionError("The desktop session expired. Sign in again.")
        if enabled:
            self.application.memory.enable_context()
        else:
            self.application.memory.disable_context()

    def memory_context_enabled(self) -> bool:
        if self.sessions.current_identity() != self.identity:
            raise PermissionError("The desktop session expired. Sign in again.")
        return self.application.memory.context_enabled

    def _require_live_session(self) -> str:
        current = self.sessions.current_identity()
        if current != self.identity:
            raise PermissionError("The desktop session expired. Sign in again.")
        return self.identity.actor_id

    def list_specialists(self) -> tuple[dict, ...]:
        return self.application.list_specialists(actor_id=self._require_live_session())

    def propose_agent_plan(self, goal: str):
        actor_id = self._require_live_session()
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 4000:
            raise ValueError("Plan goal must contain 1-4000 characters.")
        return self.application.propose_agent_task(
            actor_id=actor_id,
            idempotency_key="desktop-" + uuid.uuid4().hex,
            goal=goal.strip(),
        )

    def get_agent_plan(self, plan_id: str):
        return self.application.get_agent_plan(
            actor_id=self._require_live_session(), plan_id=plan_id
        )

    def dispatch_agent_plan(self, plan_id: str):
        return self.application.dispatch_agent_plan(
            actor_id=self._require_live_session(), plan_id=plan_id
        )

    def cancel_agent_plan(self, plan_id: str):
        return self.application.cancel_agent_plan(
            actor_id=self._require_live_session(), plan_id=plan_id
        )

    def _worker_owner_id(self) -> str | None:
        """Return only this controller's actor while its exact session remains live."""
        return self.identity.actor_id if self.sessions.current_identity() == self.identity else None

    def run_worker_cycle(self):
        """Run one bounded batch of already-approved work after live-session authorization."""
        actor_id = self._require_live_session()
        if self.worker_supervisor is None:
            raise RuntimeError("The supervised desktop worker is not configured.")
        if self.application.task_runtime is None or not self.application.task_runtime.is_authorized(
            actor_id=actor_id, action="task:approve", resource_id="",
        ):
            raise PermissionError("The current session cannot run approved specialist work.")
        report = self.worker_supervisor.run_cycle()
        # Detect expiry/account switching that happened while a synchronous
        # provider call was in flight; the bridge will then revoke the session.
        self._require_live_session()
        return report

    def list_events(self, *, limit: int = 50):
        """List only this authenticated owner's event-inbox metadata."""
        owner_id = self._require_live_session()
        if self.event_inbox_store is None:
            raise RuntimeError("The desktop event inbox is not configured.")
        return self.event_inbox_store.list(owner_id=owner_id, limit=limit)

    def get_event(self, event_id: str):
        """Read one event's public metadata only within the live owner's scope."""
        owner_id = self._require_live_session()
        if self.event_inbox_store is None:
            raise RuntimeError("The desktop event inbox is not configured.")
        return self.event_inbox_store.get(event_id, owner_id=owner_id)

    def list_tasks(self, *, state: str | None = None, limit: int = 50):
        return self.application.list_tasks(
            actor_id=self._require_live_session(), state=state, limit=limit
        )

    def get_task(self, task_id: str):
        return self.application.get_task(
            actor_id=self._require_live_session(), task_id=task_id
        )

    def task_progress(self, task_id: str, *, after_sequence: int = 0, limit: int = 50):
        return self.application.task_progress(
            actor_id=self._require_live_session(), task_id=task_id,
            after_sequence=after_sequence, limit=limit,
        )

    def approve_task(self, task_id: str, *, expected_version: int):
        return self.application.approve_task(
            actor_id=self._require_live_session(), task_id=task_id,
            session_id=self.identity.session_id, expected_version=expected_version,
        )

    def cancel_task(self, task_id: str, *, expected_version: int):
        return self.application.cancel_task(
            actor_id=self._require_live_session(), task_id=task_id,
            expected_version=expected_version,
        )

    def connect_remote_cloud(self, base_url: str, username: str, password: str):
        """Authenticate a separate cloud owner session over HTTPS; password is never retained."""
        self._require_live_session()
        if self.remote_owner_client is not None:
            raise RuntimeError("Disconnect the existing cloud session before connecting another account.")
        client = RemoteYukiOwnerClient(base_url)
        session = client.login(username, password)
        self.remote_owner_client = client
        return {
            "owner_id": session.owner_id,
            "username": session.username,
            "role": session.role,
            "expires_at": session.expires_at,
        }

    def disconnect_remote_cloud(self) -> bool:
        """Revoke the cloud owner session before discarding its in-memory token."""
        self._require_live_session()
        if not self.stop_remote_worker(timeout=120):
            raise RuntimeError("Remote inference worker is still stopping; cloud session was not disconnected.")
        if self.remote_owner_client is None:
            return False
        client = self.remote_owner_client
        result = client.logout()
        self.remote_owner_client = None
        return result

    def create_remote_pairing_challenge(self) -> dict:
        self._require_live_session()
        if self.remote_owner_client is None:
            raise PermissionError("Connect an authenticated Yuki cloud account first.")
        return self.remote_owner_client.create_pairing_challenge()

    def pair_remote_device(self, code: str, name: str) -> dict:
        """Pair a device and vault its token; compensate by revoking if vaulting fails."""
        self._require_live_session()
        if self.remote_owner_client is None:
            raise PermissionError("Connect an authenticated Yuki cloud account first.")
        paired = self.remote_owner_client.pair_device(code, name)
        device = paired.get("device")
        token = paired.get("device_token")
        if not isinstance(device, dict) or not isinstance(device.get("device_id"), str):
            raise RuntimeError("Cloud pairing returned an invalid device record.")
        device_id = device["device_id"]
        if not isinstance(token, str):
            raise RuntimeError("Cloud pairing returned an invalid device credential.")
        try:
            self.remote_device_store.save(device_id, token)
        except Exception:
            # Never leave a cloud credential active when secure local storage fails.
            try:
                self.remote_owner_client.revoke_device(device_id)
            except Exception:
                pass
            raise
        return device

    def list_remote_devices(self) -> list[dict]:
        self._require_live_session()
        if self.remote_owner_client is None:
            raise PermissionError("Connect an authenticated Yuki cloud account first.")
        return self.remote_owner_client.list_devices()

    def revoke_remote_device(self, device_id: str) -> bool:
        """Revoke at the cloud before deleting the matching local vault entry."""
        self._require_live_session()
        if self._remote_worker_device_id == device_id and not self.stop_remote_worker(timeout=120):
            raise RuntimeError("Remote inference worker is still stopping; device was not revoked.")
        if self.remote_owner_client is None:
            raise PermissionError("Connect an authenticated Yuki cloud account first.")
        self.remote_owner_client.revoke_device(device_id)
        self.remote_device_store.delete(device_id)
        return True

    def submit_remote_inference(self, *, model_id: str, device_id: str, input_text: str) -> dict:
        self._require_live_session()
        if self.remote_owner_client is None:
            raise PermissionError("Connect an authenticated Yuki cloud account first.")
        # Require a locally vaulted credential as evidence this desktop paired the device.
        if self.remote_device_store.get(device_id) is None:
            raise PermissionError("This desktop has no securely stored credential for that device.")
        return self.remote_owner_client.submit_inference(
            model_id=model_id, device_id=device_id, input_text=input_text,
        )

    def run_remote_worker_once(self, *, base_url: str, device_id: str, model_id: str):
        """Run one explicitly requested lease-fenced job using the local Ollama provider."""
        self._require_live_session()
        token = self.remote_device_store.get(device_id)
        if token is None:
            raise PermissionError("This desktop has no securely stored credential for that device.")
        from providers.ollama import OllamaProvider
        provider = getattr(getattr(self.application, "session", None), "provider", None)
        if not isinstance(provider, OllamaProvider):
            raise RuntimeError("Remote device execution currently requires a configured local Ollama provider.")
        from automation.remote_inference_client import RemoteInferenceJobClient
        from automation.local_inference_worker import LocalInferenceWorker
        client = RemoteInferenceJobClient(base_url, token)
        worker = LocalInferenceWorker(client, token, {model_id: provider})
        return worker.run_once()

    def start_remote_worker(self, *, base_url: str, device_id: str, model_id: str):
        """Start explicit background processing for one paired device/model."""
        self._require_live_session()
        if self.remote_worker_supervisor is not None and self.remote_worker_supervisor.running:
            raise RuntimeError("A remote inference worker is already running.")
        token = self.remote_device_store.get(device_id)
        if token is None:
            raise PermissionError("This desktop has no securely stored credential for that device.")
        from providers.ollama import OllamaProvider
        provider = getattr(getattr(self.application, "session", None), "provider", None)
        if not isinstance(provider, OllamaProvider):
            raise RuntimeError("Remote device execution currently requires a configured local Ollama provider.")
        from automation.remote_inference_client import RemoteInferenceJobClient
        from automation.local_inference_worker import LocalInferenceWorker
        from automation.remote_inference_supervisor import RemoteInferenceSupervisor
        client = RemoteInferenceJobClient(base_url, token)
        worker = LocalInferenceWorker(client, token, {model_id: provider})
        supervisor = RemoteInferenceSupervisor(worker, authorization_check=lambda: self.sessions.current_identity() == self.identity)
        supervisor.start()
        self.remote_worker_supervisor = supervisor
        self._remote_worker_device_id = device_id
        return supervisor.health

    def stop_remote_worker(self, *, timeout: float | None = 120) -> bool:
        """Request graceful stop and wait for the in-flight bounded provider call."""
        supervisor = self.remote_worker_supervisor
        if supervisor is None:
            return True
        stopped = supervisor.stop(timeout=timeout)
        if stopped:
            self._remote_worker_device_id = None
        return stopped

    def remote_worker_health(self):
        self._require_live_session()
        return None if self.remote_worker_supervisor is None else self.remote_worker_supervisor.health

    def get_remote_inference(self, job_id: str) -> dict:
        self._require_live_session()
        if self.remote_owner_client is None:
            raise PermissionError("Connect an authenticated Yuki cloud account first.")
        return self.remote_owner_client.get_inference(job_id)

    def cancel_remote_inference(self, job_id: str) -> bool:
        self._require_live_session()
        if self.remote_owner_client is None:
            raise PermissionError("Connect an authenticated Yuki cloud account first.")
        return self.remote_owner_client.cancel_inference(job_id)

    def _validate_migration_destination(self, destination: Path) -> Path:
        raw = Path(destination).expanduser()
        if raw.is_symlink():
            raise ValueError("Migration destination must not be a symbolic link.")
        target = raw.resolve()
        live_data = desktop_data_root().resolve()
        if target == live_data or target in live_data.parents or live_data in target.parents:
            raise ValueError("Migration destination must be separate from the active Yuki profile.")
        return target

    def preview_migration(self, source: Path, destination: Path):
        self._require_live_session()
        target = self._validate_migration_destination(destination)
        return preview_migration(Path(source), target)

    def migrate_data(self, source: Path, destination: Path) -> dict:
        self._require_live_session()
        target = self._validate_migration_destination(destination)
        return migrate_data(Path(source), target)

    def create_backup(
        self, destination: Path, passphrase: str, *, include_memory_key: bool = False,
    ) -> dict:
        self._require_live_session()
        additional_roots = {}
        if self.workspace_path is not None:
            if self.workspace_path.exists() or self.workspace_path.is_symlink():
                additional_roots["workspace"] = self.workspace_path
        memory_key_export = None
        if include_memory_key:
            from core.profile_identity import load_or_create_profile_id
            profile_root = desktop_data_root()
            memory_file = profile_root / "memory.enc.json"
            if memory_file.exists() or memory_file.is_symlink():
                profile_id = load_or_create_profile_id(profile_root)
                memory_key_export = self.application.memory.export_key_for_encrypted_backup(profile_id)
        return create_encrypted_backup(
            desktop_data_root(), Path(destination), passphrase,
            additional_roots=additional_roots,
            memory_key_export=memory_key_export,
        )

    def restore_backup(
        self, backup: Path, destination: Path, passphrase: str, *,
        import_memory_key: bool = False,
    ) -> dict:
        self._require_live_session()
        destination_path = Path(destination).expanduser()
        if destination_path.is_symlink():
            raise ValueError("Restore destination must not be a symbolic link.")
        target = destination_path.resolve()
        live_data = desktop_data_root().resolve()
        if target == live_data or live_data in target.parents or target in live_data.parents:
            raise ValueError("Restore destination must be separate from the active Yuki profile.")
        if self.workspace_path is not None:
            live_workspace = self.workspace_path.resolve()
            if (
                target == live_workspace
                or live_workspace in target.parents
                or target in live_workspace.parents
            ):
                raise ValueError("Restore destination must be separate from the active Yuki workspace.")
        keyring_module = None
        if import_memory_key:
            from ui.desktop.auth import load_os_keyring
            keyring_module = load_os_keyring()
        return restore_encrypted_backup(
            Path(backup), target, passphrase,
            keyring_module=keyring_module,
            import_memory_key=import_memory_key,
        )

    def logout(self) -> bool:
        """Revoke the authenticated session before best-effort local cleanup."""
        errors: list[Exception] = []
        revoked = False
        if not self.stop_remote_worker(timeout=120):
            raise RuntimeError("Remote inference worker did not stop; sign-out is paused to avoid leaving it authorized.")
        if self.remote_owner_client is not None:
            remote = self.remote_owner_client
            try:
                remote.logout()
            except Exception as exc:
                # Local sign-out must still proceed. Drop the in-memory token even
                # when the cloud is unreachable; its server-side expiry remains
                # the final revocation bound.
                remote.owner_token = None
                errors.append(exc)
            finally:
                self.remote_owner_client = None

        try:
            # Cancel work authorized by this exact session before revoking its
            # credentials. The store serializes this against worker claims.
            self.application.revoke_session_tasks(session_id=self.identity.session_id)
        except Exception as exc:
            errors.append(exc)

        try:
            # Revoke credentials even if durable task cleanup failed.
            revoked = self.sessions.logout()
        except Exception as exc:
            errors.append(exc)

        for cleanup in (
            self.application.reset_conversation,
            self.application.memory.disable,
        ):
            try:
                cleanup()
            except Exception as exc:
                errors.append(exc)

        if errors:
            raise RuntimeError(
                "Yuki could not complete every logout operation; verify session status."
            ) from errors[0]
        return revoked
