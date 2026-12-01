"""Opt-in gate-first Docker execution orchestration.

This path is deliberately separate from DockerSandboxExecutor.execute(). It
creates a gate-only container, obtains trusted live evidence, releases the
execution-bound authorization, and delegates bounded post-exec monitoring to
an operator-supplied monitor. There is no direct-command fallback.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Callable

from automation.agent_execution_spec import AgentExecutionSpec
from core.execution_gate_docker import (
    _validate_private_directory_chain,
    build_gate_container_create_argv,
)
from core.execution_gate_docker_lifecycle import CreatedGateContainer, DockerGateContainerClient
from core.execution_gate_session import ExecutionGateAuthorizationSession
from core.gate_first_post_exec_monitor import DockerGatePostExecMonitor
from core.gate_resource_reconciliation_journal import (
    GateResourceReconciliationJournal, GateResourceReconciler,
)
from core.sandbox_executor import SandboxExecutionProfile, SandboxExecutionResult
from core.sandbox_policy import SandboxPolicy


class GateFirstExecutionError(RuntimeError):
    """Gate-first execution failed closed or could not be monitored safely."""


class GateFirstDockerSandboxExecutor:
    """Compose the gate session, Docker lifecycle, evidence collector and monitor.

    The monitor is mandatory and must bound output, wall time, cancellation and
    lease-loss handling. Container removal and private-directory cleanup remain
    owned by this class and run for every outcome.
    """

    def __init__(
        self,
        *,
        docker_client: DockerGateContainerClient,
        docker_binary: str,
        apparmor_profile: str,
        private_directory_root: str,
        expected_gate_host_uid: int,
        uid_resolver: Callable[[int], int],
        exec_observer: Callable[..., bool],
        supervisor_collector_factory: Callable[..., object],
        host_preflight: Callable[[], object] | None = None,
        post_exec_monitor: Callable[..., SandboxExecutionResult] | None = None,
        session_factory: Callable[..., ExecutionGateAuthorizationSession] = ExecutionGateAuthorizationSession,
        listener_timeout_seconds: float = 30.0,
        exec_observation_timeout_seconds: float = 2.0,
        resource_journal: GateResourceReconciliationJournal | None = None,
    ) -> None:
        if not isinstance(docker_client, DockerGateContainerClient):
            raise TypeError("docker_client must be a DockerGateContainerClient")
        if type(docker_binary) is not str or not os.path.isabs(docker_binary):
            raise ValueError("docker_binary must be absolute")
        if type(apparmor_profile) is not str or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", apparmor_profile):
            raise ValueError("apparmor_profile is invalid")
        if type(private_directory_root) is not str or not os.path.isabs(private_directory_root):
            raise ValueError("private_directory_root must be absolute")
        root = str(_validate_private_directory_chain(
            Path(private_directory_root), expected_uid=os.getuid(),
        ))
        if type(expected_gate_host_uid) is not int or expected_gate_host_uid <= 0:
            raise ValueError("expected_gate_host_uid must be a non-root host UID")
        for name, callback in (
            ("uid_resolver", uid_resolver),
            ("exec_observer", exec_observer),
            ("supervisor_collector_factory", supervisor_collector_factory),
            ("session_factory", session_factory),
        ):
            if not callable(callback):
                raise TypeError(f"{name} must be callable")
        self.docker_client = docker_client
        self.docker_binary = os.path.realpath(docker_binary)
        self.apparmor_profile = apparmor_profile
        self.private_directory_root = root
        if resource_journal is not None and not isinstance(resource_journal, GateResourceReconciliationJournal):
            raise TypeError("resource_journal must be a GateResourceReconciliationJournal")
        self.resource_journal = resource_journal or GateResourceReconciliationJournal(
            database_path=str(Path(root) / "gate-resource-reconciliation.sqlite3")
        )
        self.expected_gate_host_uid = expected_gate_host_uid
        self.uid_resolver = uid_resolver
        self.exec_observer = exec_observer
        self.supervisor_collector_factory = supervisor_collector_factory
        if host_preflight is not None and not callable(host_preflight):
            raise TypeError("host_preflight must be callable when supplied")
        self.host_preflight = host_preflight
        if post_exec_monitor is not None and not callable(post_exec_monitor):
            raise TypeError("post_exec_monitor must be callable when supplied")
        self.post_exec_monitor = post_exec_monitor or DockerGatePostExecMonitor(
            docker_client=docker_client,
            output_limit_bytes=min(65_536, 16_777_216),
        )
        self.session_factory = session_factory
        self.listener_timeout_seconds = float(listener_timeout_seconds)
        self.exec_observation_timeout_seconds = float(exec_observation_timeout_seconds)

    def reconcile_pending_resources(self, *, limit: int = 100) -> tuple[str, ...]:
        """Operator-invoked reconciliation; call only after prior worker processes are stopped."""
        reconciler = GateResourceReconciler(
            journal=self.resource_journal, docker_client=self.docker_client,
            private_directory_root=self.private_directory_root,
        )
        return reconciler.reconcile_pending(limit=limit)

    def validate_deployment_host(self) -> object:
        """Run the operator-owned host preflight before worker service startup."""
        if not callable(self.host_preflight):
            raise GateFirstExecutionError("gate-first deployment requires an operator-owned host preflight")
        try:
            report = self.host_preflight()
        except Exception as exc:
            raise GateFirstExecutionError("gate-first host preflight failed") from exc
        required = {
            "platform": "linux",
            "user_namespace_mapping_verified": True,
            "release_publisher_ownership_verified": True,
            "trusted_observer_configuration_verified": True,
            "host_procfs_visibility_verified": True,
            "host_capabilities_verified": True,
            "trusted_identity_callbacks": True,
            "trusted_supervisor_collector": True,
            "trusted_evidence_builder": True,
        }
        if not isinstance(report, dict) or any(report.get(key) != value for key, value in required.items()):
            raise GateFirstExecutionError("gate-first host preflight report is incomplete or untrusted")
        if report.get("service_uid") != self.expected_gate_host_uid:
            raise GateFirstExecutionError("gate-first host preflight service UID does not match executor identity")
        if report.get("docker_binary") != self.docker_binary:
            raise GateFirstExecutionError("gate-first host preflight Docker executable does not match executor")
        if report.get("docker_socket") != self.docker_client.docker_host.removeprefix("unix://"):
            raise GateFirstExecutionError("gate-first host preflight Docker socket does not match lifecycle client")
        try:
            if self.resource_journal.pending(limit=1):
                raise GateFirstExecutionError(
                    "unresolved gate resources remain; stop prior workers and run explicit operator reconciliation before startup"
                )
        except GateFirstExecutionError:
            raise
        except Exception as exc:
            raise GateFirstExecutionError(
                "durable gate resource journal could not be checked; worker startup is blocked"
            ) from exc
        return report

    def execute(
        self,
        *,
        task: object,
        worker_id: str,
        execution_spec: AgentExecutionSpec,
        profile: SandboxExecutionProfile,
        cancellation_check: Callable[[], bool] | None = None,
        lifecycle_callback: Callable[[str, str, SandboxExecutionResult | None], None] | None = None,
    ) -> SandboxExecutionResult:
        task_id = getattr(task, "run_id", None) or getattr(task, "task_id", None)
        owner_id = getattr(task, "owner_id", None)
        if (
            type(task_id) is not str or not task_id
            or type(owner_id) is not str or not owner_id
            or getattr(task, "state", None) != "running"
            or getattr(task, "lease_owner", None) != worker_id
            or not isinstance(execution_spec, AgentExecutionSpec)
            or getattr(task, "agent_execution_spec_id", None) != execution_spec.spec_id
            or profile.spec_id != execution_spec.spec_id
        ):
            raise GateFirstExecutionError("task lease or immutable execution specification is invalid")
        if cancellation_check is not None and not callable(cancellation_check):
            raise TypeError("cancellation_check must be callable")
        if lifecycle_callback is not None and not callable(lifecycle_callback):
            raise TypeError("lifecycle_callback must be callable")
        if "sandbox.execute" not in execution_spec.capabilities:
            raise GateFirstExecutionError("execution specification does not request sandbox execution")
        if (
            execution_spec.budget.max_runtime_seconds > profile.policy.timeout_seconds
            or execution_spec.budget.max_memory_mb > profile.policy.memory_mb
        ):
            raise GateFirstExecutionError("sandbox profile does not satisfy the execution budget")
        profile.policy.validate()

        private_dir = str(Path(self.private_directory_root) / ("yuki-gate-" + uuid.uuid4().hex))
        container_name = "yuki-" + uuid.uuid4().hex
        intent = self.resource_journal.begin(
            task_id=task_id, worker_id=worker_id,
            private_directory=private_dir, container_name=container_name,
        )
        directory_created = False
        try:
            os.mkdir(private_dir, 0o700)
            directory_created = True
            os.chmod(private_dir, 0o700)
            self.resource_journal.mark_directory_ready(intent.execution_id)
        except BaseException as setup_error:
            try:
                # Never remove a path this invocation did not successfully create.
                # A collision or pre-existing path is an unresolved intent for
                # explicit reconciliation after this process has exited.
                if directory_created:
                    if os.path.islink(private_dir) or not os.path.isdir(private_dir):
                        raise GateFirstExecutionError("partial private gate path changed identity during setup")
                    os.rmdir(private_dir)
                    self.resource_journal.mark_container_absent(intent.execution_id)
                    self.resource_journal.mark_directory_absent(intent.execution_id)
                    self.resource_journal.complete(intent.execution_id)
            except BaseException as cleanup_error:
                raise GateFirstExecutionError(
                    "private gate directory setup failed and durable reconciliation is required"
                ) from cleanup_error
            raise setup_error
        container: CreatedGateContainer | None = None
        create_attempted = False
        session = None
        cleanup_ok = True
        started = time.monotonic()
        lifecycle_started = False
        terminal_event_attempted = False
        terminal_event: tuple[str, SandboxExecutionResult | None] | None = None
        try:
            session = self.session_factory(
                private_gate_directory=private_dir,
                task_id=task_id,
                worker_id=worker_id,
                spec_id=profile.spec_id,
                image=profile.image,
                expected_host_uid=self.expected_gate_host_uid,
                uid_resolver=self.uid_resolver,
                exec_observer=self.exec_observer,
                listener_timeout_seconds=self.listener_timeout_seconds,
                exec_observation_timeout_seconds=self.exec_observation_timeout_seconds,
            )
            session.open()
            labels = {
                "yuki.managed_by": "yuki",
                "yuki.task_id": task_id,
                "yuki.worker_id": worker_id,
                "yuki.owner_sha256": hashlib.sha256(owner_id.encode("utf-8")).hexdigest(),
                "yuki.profile_id": profile.spec_id,
                "yuki.image_digest": profile.image.rsplit("@", 1)[-1],
            }
            workspace_path = profile.workspace_resolver(task)
            create_argv = build_gate_container_create_argv(
                docker_binary=self.docker_binary,
                policy=profile.policy,
                image=profile.image,
                workspace=workspace_path,
                gate_arguments=session.gate_arguments,
                private_gate_directory=session.private_gate_directory,
                container_name=container_name,
                apparmor_profile=self.apparmor_profile,
                container_labels=labels,
            )
            if cancellation_check is not None and cancellation_check() is True:
                raise GateFirstExecutionError("task was cancelled before gate container creation")
            create_attempted = True
            container = self.docker_client.create(argv=create_argv, container_name=container_name)
            self.resource_journal.record_container(intent.execution_id, container.container_id)
            self.docker_client.verify_created_container(
                container=container, expected_image=profile.image,
                expected_labels=labels,
                expected_entrypoint="/usr/local/bin/yuki-execution-gate",
                expected_cmd=session.gate_arguments,
                expected_user=f"{os.getuid()}:{os.getgid()}",
                expected_apparmor_profile=self.apparmor_profile,
                expected_memory_mb=profile.policy.memory_mb,
                expected_cpu_millis=profile.policy.cpu_millis,
                expected_max_processes=profile.policy.max_processes,
                expected_workspace=str(Path(workspace_path).resolve(strict=True)),
                expected_workspace_writable="write_workspace" in profile.policy.capabilities,
                expected_gate_directory=str(Path(session.private_gate_directory).resolve(strict=True)),
            )
            self.docker_client.start(container)

            collector = self.supervisor_collector_factory(
                gate_identity_binder=session.bind_gate_identity,
                gate_releaser=session.release,
            )
            snapshot = collector(
                task_id, worker_id, container.name, execution_spec, profile,
            )
            # Collector returns only after the session has observed the exact
            # authorized argv in the same gate PID. This is the first safe
            # point to publish task.sandbox.started.
            if lifecycle_callback is not None:
                lifecycle_callback("task.sandbox.started", container.container_id, None)
                lifecycle_started = True
            if cancellation_check is not None and cancellation_check() is True:
                raise GateFirstExecutionError("task lease was cancelled after gate release")
            result = self.post_exec_monitor(
                container=container,
                snapshot=snapshot,
                task=task,
                execution_spec=execution_spec,
                profile=profile,
                started_at=started,
                cancellation_check=cancellation_check,
            )
            if not isinstance(result, SandboxExecutionResult):
                raise GateFirstExecutionError("post-exec monitor returned an invalid result")
            if result.container_id != container.container_id:
                raise GateFirstExecutionError("post-exec monitor returned a mismatched container identity")
            if lifecycle_callback is not None:
                kind = "task.sandbox.cancelled" if result.cancelled else (
                    "task.sandbox.completed" if result.exit_code == 0 and not result.timed_out and not result.output_truncated
                    else "task.sandbox.failed"
                )
                terminal_event = (kind, result)
            if result.timed_out or result.cancelled or result.output_truncated or result.exit_code != 0:
                raise GateFirstExecutionError("gate-first task did not complete within its verified execution bounds")
            return result
        except BaseException as execution_error:
            if lifecycle_started and lifecycle_callback is not None and terminal_event is None:
                try:
                    cancelled = cancellation_check is not None and cancellation_check() is True
                except BaseException:
                    cancelled = True
                terminal_event = (
                    "task.sandbox.cancelled" if cancelled else "task.sandbox.failed",
                    None,
                )
            raise execution_error
        finally:
            if session is not None:
                try:
                    session.close()
                except BaseException:
                    cleanup_ok = False
            container_absent = not create_attempted
            if container is not None:
                try:
                    container_absent = self.docker_client.remove_container(container_id=container.container_id)
                except BaseException:
                    container_absent = False
            if container_absent:
                try:
                    self.resource_journal.mark_container_absent(intent.execution_id)
                except BaseException:
                    cleanup_ok = False
            else:
                cleanup_ok = False
            directory_absent = False
            if container_absent:
                # The gate directory is bind-mounted into the container. Never
                # remove it while Docker may still own a live or uncertain
                # container; leave it intact for durable reconciliation.
                try:
                    shutil.rmtree(private_dir)
                    directory_absent = True
                except FileNotFoundError:
                    directory_absent = True
                except BaseException:
                    cleanup_ok = False
            else:
                cleanup_ok = False
            if directory_absent and container_absent:
                try:
                    self.resource_journal.mark_directory_absent(intent.execution_id)
                    self.resource_journal.complete(intent.execution_id)
                except BaseException:
                    cleanup_ok = False
            if not cleanup_ok:
                # Never publish a terminal lifecycle event while the daemon may
                # still own a live container. Cleanup uncertainty is not exit.
                raise GateFirstExecutionError(
                    "gate-first cleanup could not be verified; operator reconciliation is required"
                )
            if lifecycle_started and lifecycle_callback is not None and terminal_event is not None:
                terminal_event_attempted = True
                try:
                    lifecycle_callback(
                        terminal_event[0],
                        container.container_id,
                        terminal_event[1],
                    )
                except BaseException as lifecycle_error:
                    raise GateFirstExecutionError(
                        "sandbox terminal lifecycle event could not be recorded after cleanup"
                    ) from lifecycle_error
