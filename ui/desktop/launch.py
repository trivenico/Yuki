"""Native PySide6 desktop companion for Yuki.

Qt remains optional and is imported only inside run(). Provider work runs on a
single background worker; widgets never access provider clients or stores.
"""
from __future__ import annotations

import sys
from typing import Any

from core.portable_paths import desktop_data_root, workspace_path as resolve_workspace_path


def _close_expired_controller(controller: Any) -> Exception | None:
    """Best-effort revoke and close a controller before returning to login.

    Authorization failures can arrive from background workers after the
    authenticated session has already expired. Attempt complete cleanup before
    returning to login; callers retain the closed controller if cleanup fails so
    the owner can retry revocation without reopening session actions.
    """
    if controller is None:
        return None
    try:
        controller.logout()
    except Exception as exc:
        return exc
    return None


def _close_voice_session(session: Any, status_label: Any) -> Exception | None:
    """Best-effort microphone teardown that cannot block session revocation."""
    if session is None:
        return None
    try:
        session.close()
    except Exception as exc:
        status_label.setText(
            "Warning: microphone cleanup failed (" + type(exc).__name__ + ")."
        )
        return exc
    return None




def _retire_voice_session(session: Any, status_label: Any) -> bool:
    """Revoke microphone capture and close the session without losing cleanup errors."""
    if session is None:
        return False
    failed = False
    try:
        session.disable()
    except Exception as exc:
        failed = True
        status_label.setText(
            "Warning: microphone interruption failed (" + type(exc).__name__ + ")."
        )
    if _close_voice_session(session, status_label) is not None:
        failed = True
    return failed


def _close_retired_speech_session(session: Any, status_label: Any) -> Exception | None:
    """Close a revoked speech backend only after its playback worker has exited."""
    if session is None:
        return None
    try:
        session.close()
    except Exception as exc:
        status_label.setText(
            "Warning: retired speech backend cleanup failed ("
            + type(exc).__name__ + ")."
        )
        return exc
    return None


def _retire_speech_session(
    session: Any, *, playback_active: bool, status_label: Any,
) -> bool:
    """Revoke speech immediately and close now only when no worker uses it.

    Returns True when disable/close reported an error. Active playback owns the
    final close in its completion callback, after speak_stream() has returned.
    """
    if session is None:
        return False
    failed = False
    try:
        session.disable()
    except Exception as exc:
        failed = True
        status_label.setText(
            "Warning: spoken-reply interruption failed ("
            + type(exc).__name__ + ")."
        )
    if playback_active:
        return failed
    try:
        session.close()
    except Exception as exc:
        failed = True
        status_label.setText(
            "Warning: spoken-reply backend cleanup failed ("
            + type(exc).__name__ + ")."
        )
    return failed

def _close_startup_resources(resources) -> tuple[Any, ...]:
    """Best-effort reverse-order cleanup; return resources needing retry."""
    seen: set[int] = set()
    failed = []
    for resource in reversed(tuple(resources)):
        if resource is None or id(resource) in seen:
            continue
        seen.add(id(resource))
        close = getattr(resource, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                # Keep a strong reference so the caller can report/retry cleanup;
                # never silently lose the only handle to a failed resource.
                failed.append(resource)
    return tuple(failed)


def _restrict_session_to_logout_retry(
    tabs: Any,
    chat_controls: tuple[Any, ...],
    logout_button: Any,
    chat_status: Any,
) -> None:
    """Leave only the retry-sign-out control usable after failed revocation."""
    for index in range(tabs.count()):
        tabs.setTabEnabled(index, index == 0)
    for control in chat_controls:
        control.setEnabled(False)
    logout_button.setText("Retry sign out")
    logout_button.setEnabled(True)
    chat_status.setEnabled(True)


def _shutdown_desktop_services(lifecycle: Any, controller: Any, sessions: Any) -> None:
    """Revoke the active owner session, then close process resources."""
    def revoke_active_session():
        if controller is not None:
            controller.logout()
        elif sessions is not None:
            sessions.logout()

    if lifecycle is not None:
        lifecycle.close(before_close=revoke_active_session)
    else:
        revoke_active_session()


def _cleanup_failed_desktop_initialization(
    lifecycle: Any, sessions: Any, controller: Any = None,
) -> Exception | None:
    """Revoke the active controller/session and close services after startup failure."""
    if lifecycle is None:
        return None
    try:
        _shutdown_desktop_services(lifecycle, controller, sessions)
    except Exception as exc:
        # Lifecycle retains failed revocation/resource hooks for closeEvent retry.
        return exc
    return None


def _build_services():
    from core.auth import BuiltInAuthService, task_permission_authorizer
    from core.config import load_config
    from core.portable_paths import desktop_data_root, workspace_path
    from core.provider_application_runtime import build_provider_application_runtime
    from companion.conversation import ConversationSession
    from ui.desktop.memory import create_desktop_memory
    from ui.desktop.storage import prepare_private_desktop_root
    from core.skill_install_approval import LocalSkillInstallApprovalStore
    from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
    from automation.specialist_catalog import build_specialist_agents
    from automation.task_runtime import TaskRuntime
    from automation.workflow_store import WorkflowRunStore
    from automation.desktop_worker_runtime import (
        authorize_desktop_task_action,
        build_desktop_worker_runtime,
    )
    from ui.desktop.auth import DesktopSessionManager, load_os_keyring
    from ui.desktop.lifecycle import DesktopServiceLifecycle
    from learning.service import OwnerLearningService

    config = load_config()
    from pathlib import Path
    portable_storage = bool(__import__("os").environ.get("YUKI_HOME", "").strip())
    root = prepare_private_desktop_root(
        desktop_data_root(), require_existing_parent=portable_storage,
        require_separate_volume=portable_storage,
    )
    learning_service = OwnerLearningService(root / "learning")
    from core.sqlite_recovery import require_healthy_sqlite_stores
    keyring = load_os_keyring()
    # Encrypted memory is validated only after authentication, against the
    # account-scoped ciphertext path and keyring namespace. Never open the
    # legacy profile-wide memory file during pre-authentication startup.
    require_healthy_sqlite_stores(
        {
            "authentication": root / "auth.sqlite3",
            "task_workflow": root / "tasks.sqlite3",
            "provider_health": root / "provider-health.sqlite3",
            "conversation_history": workspace_path(str(config["workspace"])) / "conversations.sqlite3",
        },
    )
    auth = BuiltInAuthService(str(root / "auth.sqlite3"))
    sessions = DesktopSessionManager(auth, keyring)
    provider_runtime = None
    startup_resources = [auth, sessions]
    try:
        # One process-owned provider stack is shared by desktop chat and legacy
        # session services. The authenticated session still gates every action;
        # encrypted memory and its per-session context consent remain unchanged.
        provider_runtime = build_provider_application_runtime(
            config, state_path=root / "provider-selection.json",
        )
        startup_resources.append(provider_runtime)
        provider = provider_runtime.adapter.provider
        permission_check = task_permission_authorizer(
            auth,
            session_token_provider=lambda: (
                sessions.current_identity().session_id
                if sessions.current_identity() is not None else ""
            ),
        )
        task_db = str(root / "tasks.sqlite3")
        workflow_store = WorkflowRunStore(task_db)
        startup_resources.append(workflow_store)
        runtime = TaskRuntime(
            workflow_store,
            authorize=lambda actor_id, action, resource_id: authorize_desktop_task_action(
                actor_id, action, resource_id, user_authorizer=permission_check,
            ),
            learning_service=learning_service,
        )
        startup_resources.append(runtime)
        def current_worker_owner():
            current_identity = sessions.current_identity()
            return current_identity.actor_id if current_identity is not None else None

        desktop_workers = build_desktop_worker_runtime(
            runtime, provider_runtime.manager, root,
            owner_id_provider=current_worker_owner,
            max_tasks_per_cycle=3,
        )
        worker_supervisor = desktop_workers.supervisor
        built_in_agents = (
            SpecialistAgent("research", "Research specialist", frozenset({"research"}), "emit"),
            SpecialistAgent("coding", "Software engineering specialist", frozenset({"coding"}), "emit"),
            SpecialistAgent("testing", "Quality assurance specialist", frozenset({"testing"}), "emit"),
            SpecialistAgent("reporting", "Technical reporting specialist", frozenset({"reporting"}), "emit"),
            *build_specialist_agents(),
        )
        coordinator = SpecialistAgentCoordinator(
            runtime, task_db, built_in_agents, authorize=permission_check,
        )
        startup_resources.append(coordinator)
        lifecycle = DesktopServiceLifecycle((auth, sessions, provider_runtime, runtime, coordinator))
        return auth, sessions, provider, coordinator, runtime, worker_supervisor, lifecycle, learning_service
    except Exception as startup_error:
        # Release every successfully constructed resource in reverse order.
        # Retain failed handles on the original exception for the window's
        # startup-failure path to report and retry during closeEvent.
        cleanup_failures = _close_startup_resources(startup_resources)
        if cleanup_failures:
            startup_error.yuki_cleanup_failures = cleanup_failures
        raise


def run() -> int:
    """Start Yuki Desktop, or run a display-independent packaged-runtime smoke test."""
    if "--smoke-test" in sys.argv[1:]:
        # Exercise bundled first-run resources and Qt without touching the
        # runner's normal profile. Frozen windowed executables have no console,
        # so persist diagnostics when CI supplies a log path.
        import os
        import traceback
        from pathlib import Path
        from tempfile import TemporaryDirectory

        log_path = os.environ.get("YUKI_SMOKE_TEST_LOG")
        def smoke_log(message):
            if log_path:
                try:
                    with Path(log_path).open("a", encoding="utf-8") as stream:
                        stream.write(message + "\n")
                except OSError:
                    pass

        smoke_log("stage: python-entry")
        try:
            with TemporaryDirectory(prefix="yuki-desktop-smoke-") as temporary_root:
                os.environ["YUKI_CONFIG"] = str(Path(temporary_root) / "config.yaml")
                from core.config import load_config

                smoke_config = load_config()
                smoke_log("stage: packaged-config-loaded")
                if smoke_config.get("name") != "Yuki":
                    raise RuntimeError("Packaged first-run configuration did not load.")
                if not (Path(temporary_root) / "config.yaml").is_file():
                    raise RuntimeError("Packaged first-run configuration was not created.")

            smoke_log("stage: before-qt-import")
            try:
                from PySide6.QtWidgets import QApplication, QLabel
            except ImportError as exc:
                raise RuntimeError(
                    "Yuki Desktop could not load PySide6 or its native Qt runtime libraries. "
                    "Install requirements-desktop.txt and the platform's Qt system dependencies."
                ) from exc
            smoke_log("stage: qt-imported")
            # Verify optional local speech packages only in frozen bundles.
            # Source-only Qt smoke jobs intentionally omit the voice extra.
            # Importing these modules does not open a microphone or download a model.
            if getattr(sys, "frozen", False):
                try:
                    import faster_whisper  # noqa: F401
                    import numpy  # noqa: F401
                    from importlib.util import find_spec
                    if find_spec("sounddevice") is None:
                        raise ImportError("sounddevice is not bundled")
                except ImportError as exc:
                    raise RuntimeError(
                        "Packaged local voice dependencies could not be imported."
                    ) from exc
                # Do not import sounddevice here: PortAudio initialization can
                # require an active host audio server, which headless CI lacks.
                smoke_log("stage: voice-dependencies-discovered")
            app = QApplication.instance() or QApplication([sys.argv[0]])
            probe = QLabel("Yuki Desktop runtime OK")
            smoke_log("stage: app-created")
            probe.show()
            app.processEvents()
            if not probe.isVisible():
                raise RuntimeError("Qt could not initialize a visible desktop widget.")
            smoke_log("stage: widget-visible")
            probe.close()
            app.processEvents()
            smoke_log("stage: success")
            return 0
        except BaseException:
            log_path = os.environ.get("YUKI_SMOKE_TEST_LOG")
            if log_path:
                try:
                    Path(log_path).write_text("stage: python-exception\n" + traceback.format_exc(), encoding="utf-8")
                except OSError:
                    pass
            raise

    try:
        from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot, Qt
        from PySide6.QtWidgets import (
            QApplication, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
            QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
            QStackedWidget, QVBoxLayout, QWidget, QTabWidget,
            QListWidget, QListWidgetItem, QTextEdit, QFileDialog,
        )
    except ImportError as exc:
        raise RuntimeError(
            "Yuki Desktop requires the optional dependencies. "
            "Install them with: python -m pip install -r requirements-desktop.txt"
        ) from exc

    from core.config import load_config
    from companion.conversation import ConversationSession
    from ui.desktop.memory import create_desktop_memory
    from ui.desktop.bootstrap import DesktopStartupError, build_desktop_context
    from ui.desktop.controller import DesktopCompanionController

    class WorkerSignals(QObject):
        finished = Signal(str, object)
        phase = Signal(str)

    class ChatWorker(QRunnable):
        def __init__(self, controller: DesktopCompanionController, message: str):
            super().__init__()
            self.controller = controller
            self.message = message
            self.signals = WorkerSignals()

        @Slot()
        def run(self):
            try:
                self.signals.finished.emit(self.controller.respond(self.message), None)
            except Exception as exc:
                self.signals.finished.emit("", exc)

    class VoiceWorkerSignals(QObject):
        finished = Signal(str, object, object)
        phase = Signal(str)

    class VoiceWorker(QRunnable):
        def __init__(self, session):
            super().__init__()
            self.session = session
            self.signals = VoiceWorkerSignals()

        @Slot()
        def run(self):
            try:
                transcript = self.session.capture_and_transcribe(
                    seconds=5,
                    on_capture_complete=lambda: self.signals.phase.emit("transcribing"),
                )
                self.signals.finished.emit(transcript, None, self.session)
            except Exception as exc:
                self.signals.finished.emit("", exc, self.session)


    class SpeechWorkerSignals(QObject):
        finished = Signal(object, object, object, object)

    class SpeechWorker(QRunnable):
        def __init__(self, session, reply: str):
            super().__init__()
            self.session = session
            self.reply = reply
            self.signals = SpeechWorkerSignals()

        @Slot()
        def run(self):
            try:
                result = self.session.speak_reply(
                    self.reply, voice_mode_active=True,
                )
                self.signals.finished.emit(result, None, self.session, self)
            except Exception as exc:
                self.signals.finished.emit(None, exc, self.session, self)

    class PlanWorkerSignals(QObject):
        finished = Signal(object, object)

    class PlanWorker(QRunnable):
        def __init__(self, controller: DesktopCompanionController, goal: str):
            super().__init__()
            self.controller = controller
            self.goal = goal
            self.signals = PlanWorkerSignals()

        @Slot()
        def run(self):
            try:
                self.signals.finished.emit(
                    self.controller.propose_agent_plan(self.goal), None
                )
            except Exception as exc:
                self.signals.finished.emit(None, exc)

    class TaskCycleWorkerSignals(QObject):
        finished = Signal(object, object)

    class TaskCycleWorker(QRunnable):
        """Run one explicitly requested bounded desktop worker cycle."""

        def __init__(self, controller):
            super().__init__()
            self.controller = controller
            self.signals = TaskCycleWorkerSignals()

        @Slot()
        def run(self):
            try:
                self.signals.finished.emit(self.controller.run_worker_cycle(), None)
            except Exception as exc:
                self.signals.finished.emit(None, exc)

    class BackupWorkerSignals(QObject):
        finished = Signal(object, object)

    class BackupWorker(QRunnable):
        def __init__(self, operation):
            super().__init__()
            self.operation = operation
            self.signals = BackupWorkerSignals()

        @Slot()
        def run(self):
            try:
                self.signals.finished.emit(self.operation(), None)
            except Exception as exc:
                self.signals.finished.emit(None, exc)

    class LogoutWorkerSignals(QObject):
        finished = Signal(object)

    class LogoutWorker(QRunnable):
        """Revoke the current session after preceding desktop work drains."""

        def __init__(self, controller, sessions):
            super().__init__()
            self.controller = controller
            self.sessions = sessions
            self.signals = LogoutWorkerSignals()

        @Slot()
        def run(self):
            error = None
            try:
                if self.controller is not None:
                    self.controller.logout()
                elif self.sessions is not None:
                    self.sessions.logout()
            except Exception as exc:
                error = exc
            self.signals.finished.emit(error)

    class ShutdownWorkerSignals(QObject):
        finished = Signal(object)

    class ShutdownWorker(QRunnable):
        """Run ordered service shutdown away from the Qt event thread."""

        def __init__(self, lifecycle, controller, sessions):
            super().__init__()
            self.lifecycle = lifecycle
            self.controller = controller
            self.sessions = sessions
            self.signals = ShutdownWorkerSignals()

        @Slot()
        def run(self):
            error = None
            try:
                _shutdown_desktop_services(
                    self.lifecycle, self.controller, self.sessions,
                )
            except Exception as exc:
                error = exc
            self.signals.finished.emit(error)

    class YukiWindow(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("Yuki")
            self.setMinimumSize(820, 620)
            self.pool = QThreadPool(self)
            self.pool.setMaxThreadCount(1)
            self.auth = None
            self.sessions = None
            self.provider = None
            self.lifecycle = None
            self.learning_service = None
            self.controller = None
            self.voice_session = None
            self.speech_session = None
            self.speech_worker = None
            self.busy = False
            self._logout_started = False
            self._logout_worker = None
            self._shutdown_started = False
            self._shutdown_complete = False
            self._shutdown_worker = None
            self._startup_cleanup_failures = ()
            self.current_plan = None
            self.migration_preview = None
            self._build_ui()
            self._initialize()

        def _build_ui(self):
            self.pages = QStackedWidget()
            self.setCentralWidget(self.pages)

            login = QWidget()
            login_layout = QVBoxLayout(login)
            login_layout.addWidget(QLabel("<h2>Welcome to Yuki</h2>"))
            login_layout.addWidget(QLabel("Sign in with your local Yuki account."))
            form = QFormLayout()
            self.username = QLineEdit()
            self.username.setPlaceholderText("Username")
            self.password = QLineEdit()
            self.password.setEchoMode(QLineEdit.Password)
            self.password.setPlaceholderText("Password")
            form.addRow("Username", self.username)
            form.addRow("Password", self.password)
            login_layout.addLayout(form)
            self.login_button = QPushButton("Sign in")
            self.login_button.clicked.connect(self._login)
            self.password.returnPressed.connect(self._login)
            login_layout.addWidget(self.login_button)
            self.login_status = QLabel(
                "Your password is never stored. Create the first account with "
                "'yuki auth bootstrap-admin' in the terminal."
            )
            self.login_status.setWordWrap(True)
            login_layout.addWidget(self.login_status)
            login_layout.addStretch(1)
            self.pages.addWidget(login)

            chat = QWidget()
            chat_layout = QVBoxLayout(chat)
            header = QHBoxLayout()
            self.identity_label = QLabel("Signed in")
            self.memory_toggle = QCheckBox("Use saved memory in replies")
            self.memory_toggle.setToolTip(
                "Allow saved notes to be included in this session's chat context. "
                "This does not enable automatic memory saving."
            )
            self.memory_toggle.toggled.connect(self._set_memory_context)
            self.logout_button = QPushButton("Sign out")
            self.logout_button.clicked.connect(self._logout)
            header.addWidget(self.identity_label)
            header.addStretch(1)
            header.addWidget(self.memory_toggle)
            header.addWidget(self.logout_button)
            chat_layout.addLayout(header)
            self.transcript = QPlainTextEdit()
            self.transcript.setReadOnly(True)
            self.transcript.setPlaceholderText("Your conversation appears here.")
            chat_layout.addWidget(self.transcript, 1)
            composer = QHBoxLayout()
            self.message = QLineEdit()
            self.message.setMaxLength(4000)
            self.message.setPlaceholderText("Message Yuki…")
            self.message.returnPressed.connect(self._send)
            self.send_button = QPushButton("Send")
            self.send_button.clicked.connect(self._send)
            composer.addWidget(self.message, 1)
            composer.addWidget(self.send_button)
            chat_layout.addLayout(composer)
            voice_controls = QHBoxLayout()
            self.voice_checkbox = QCheckBox("Allow microphone for this session")
            self.voice_checkbox.setChecked(False)
            self.voice_checkbox.toggled.connect(self._set_voice_enabled)
            self.voice_button = QPushButton("Speak (up to 5 seconds)")
            self.voice_button.setEnabled(False)
            self.voice_button.clicked.connect(self._start_voice_capture)
            self.voice_stop_button = QPushButton("Stop microphone")
            self.voice_stop_button.setEnabled(False)
            self.voice_stop_button.clicked.connect(self._stop_voice_capture)
            self.spoken_replies_checkbox = QCheckBox("Enable spoken replies")
            self.spoken_replies_checkbox.setChecked(False)
            self.spoken_replies_checkbox.toggled.connect(self._set_spoken_replies_enabled)
            self.speech_stop_button = QPushButton("Stop speaking")
            self.speech_stop_button.setEnabled(False)
            self.speech_stop_button.clicked.connect(self._stop_spoken_reply)
            voice_controls.addWidget(self.voice_checkbox)
            voice_controls.addWidget(self.voice_button)
            voice_controls.addWidget(self.voice_stop_button)
            voice_controls.addWidget(self.spoken_replies_checkbox)
            voice_controls.addWidget(self.speech_stop_button)
            chat_layout.addLayout(voice_controls)
            self.voice_status = QLabel("Microphone off. Spoken replies off. No background listening.")
            self.voice_status.setWordWrap(True)
            chat_layout.addWidget(self.voice_status)
            self.chat_status = QLabel("Ready")
            chat_layout.addWidget(self.chat_status)
            tabs = QTabWidget()
            tabs.addTab(chat, "Chat")

            specialists_page = QWidget()
            specialists_layout = QVBoxLayout(specialists_page)
            specialists_layout.addWidget(QLabel("Registered specialists and their routing capabilities"))
            self.specialist_list = QListWidget()
            specialists_layout.addWidget(self.specialist_list, 1)
            specialist_refresh = QPushButton("Refresh specialists")
            specialist_refresh.clicked.connect(self._refresh_specialists)
            specialists_layout.addWidget(specialist_refresh)
            tabs.addTab(specialists_page, "Specialists")

            skills_page = QWidget()
            skills_layout = QVBoxLayout(skills_page)
            skills_layout.addWidget(QLabel(
                "Installed desktop skills are untrusted data-only resources. "
                "Yuki never executes imported scripts or installs dependencies."
            ))
            skills_layout.addWidget(QLabel(
                "Preview a public GitHub skill at an immutable commit. Review the verified resource list before explicit installation approval. Imported skills remain data-only and non-executable."
            ))
            self.skill_repository_input = QLineEdit()
            self.skill_repository_input.setPlaceholderText("GitHub repository (owner/repository)")
            self.skill_commit_input = QLineEdit()
            self.skill_commit_input.setPlaceholderText("Full immutable commit SHA (40 or 64 hexadecimal characters)")
            self.skill_path_input = QLineEdit()
            self.skill_path_input.setPlaceholderText("Selected skill directory (for example: skills/research)")
            for field in (
                self.skill_repository_input, self.skill_commit_input, self.skill_path_input,
            ):
                field.textChanged.connect(self._clear_remote_skill_preview)
            skills_layout.addWidget(self.skill_repository_input)
            skills_layout.addWidget(self.skill_commit_input)
            skills_layout.addWidget(self.skill_path_input)
            skill_acquisition_actions = QHBoxLayout()
            self.skill_preview_button = QPushButton("Preview pinned repository skill")
            self.skill_preview_button.clicked.connect(self._preview_remote_skill)
            self.skill_install_button = QPushButton("Approve and install preview")
            self.skill_install_button.setEnabled(False)
            self.skill_install_button.clicked.connect(self._install_previewed_skill)
            skill_acquisition_actions.addWidget(self.skill_preview_button)
            skill_acquisition_actions.addWidget(self.skill_install_button)
            skills_layout.addLayout(skill_acquisition_actions)
            self.skill_preview_view = QPlainTextEdit()
            self.skill_preview_view.setReadOnly(True)
            self.skill_preview_view.setMaximumHeight(180)
            self.skill_preview_view.setPlaceholderText("A verified, read-only resource preview will appear here.")
            skills_layout.addWidget(self.skill_preview_view)
            self.skill_preview_state = None
            self._skill_preview_request_id = 0
            self._skill_preview_busy = False
            for field in (
                self.skill_repository_input, self.skill_commit_input, self.skill_path_input,
            ):
                field.textChanged.connect(self._clear_remote_skill_preview)
            self.installed_skill_list = QListWidget()
            skills_layout.addWidget(self.installed_skill_list, 1)
            self.installed_skill_details = QPlainTextEdit()
            self.installed_skill_details.setReadOnly(True)
            self.installed_skill_details.setMaximumHeight(180)
            self.installed_skill_details.setPlaceholderText(
                "Select an installed skill and inspect its pinned source, version and integrity metadata."
            )
            skills_layout.addWidget(self.installed_skill_details)
            skill_actions = QHBoxLayout()
            skill_refresh = QPushButton("Refresh installed skills")
            skill_refresh.clicked.connect(self._refresh_installed_skills)
            self.skill_inspect_button = QPushButton("Inspect selected")
            self.skill_inspect_button.clicked.connect(self._inspect_installed_skill)
            self.skill_remove_button = QPushButton("Remove selected")
            self.skill_remove_button.clicked.connect(self._remove_installed_skill)
            skill_actions.addWidget(skill_refresh)
            skill_actions.addWidget(self.skill_inspect_button)
            skill_actions.addWidget(self.skill_remove_button)
            skills_layout.addLayout(skill_actions)
            self.skill_status = QLabel("Sign in to inspect installed desktop skills.")
            self.skill_status.setWordWrap(True)
            skills_layout.addWidget(self.skill_status)
            tabs.addTab(skills_page, "Skills")

            plans_page = QWidget()
            plans_layout = QVBoxLayout(plans_page)
            plans_layout.addWidget(QLabel("Create a proposal. Nothing is queued until you review and dispatch it."))
            self.plan_goal = QLineEdit()
            self.plan_goal.setMaxLength(4000)
            self.plan_goal.setPlaceholderText("What should Yuki plan?")
            plans_layout.addWidget(self.plan_goal)
            self.plan_propose_button = QPushButton("Propose plan")
            self.plan_propose_button.clicked.connect(self._propose_plan)
            plans_layout.addWidget(self.plan_propose_button)
            self.plan_details = QTextEdit()
            self.plan_details.setReadOnly(True)
            self.plan_details.setPlaceholderText("A proposed plan will appear here for review.")
            plans_layout.addWidget(self.plan_details, 1)
            plan_actions = QHBoxLayout()
            self.plan_dispatch_button = QPushButton("Dispatch reviewed plan")
            self.plan_dispatch_button.setEnabled(False)
            self.plan_dispatch_button.clicked.connect(self._dispatch_plan)
            self.plan_cancel_button = QPushButton("Cancel plan")
            self.plan_cancel_button.setEnabled(False)
            self.plan_cancel_button.clicked.connect(self._cancel_plan)
            plan_actions.addWidget(self.plan_dispatch_button)
            plan_actions.addWidget(self.plan_cancel_button)
            plans_layout.addLayout(plan_actions)
            tabs.addTab(plans_page, "Plans")

            tasks_page = QWidget()
            tasks_layout = QVBoxLayout(tasks_page)
            tasks_layout.addWidget(QLabel("Durable task summaries — no worker is started from this screen."))
            self.task_list = QListWidget()
            self.task_list.currentItemChanged.connect(self._update_task_actions)
            tasks_layout.addWidget(self.task_list, 1)
            self.task_progress_view = QTextEdit()
            self.task_progress_view.setReadOnly(True)
            self.task_progress_view.setMaximumHeight(160)
            self.task_progress_view.setPlaceholderText("Select a task and view its redacted progress history.")
            tasks_layout.addWidget(self.task_progress_view)
            task_actions = QHBoxLayout()
            task_refresh = QPushButton("Refresh tasks")
            task_refresh.clicked.connect(self._refresh_tasks)
            self.task_cancel_button = QPushButton("Cancel selected task")
            self.task_cancel_button.clicked.connect(self._cancel_selected_task)
            self.task_approve_button = QPushButton("Review & approve")
            self.task_approve_button.clicked.connect(self._review_and_approve_task)
            task_progress = QPushButton("View progress")
            task_progress.clicked.connect(self._show_selected_progress)
            self.task_run_button = QPushButton("Run approved work")
            self.task_run_button.setToolTip(
                "Run one bounded cycle of already-approved tasks. No background worker is started."
            )
            self.task_run_button.clicked.connect(self._run_worker_cycle)
            task_actions.addWidget(task_refresh)
            task_actions.addWidget(task_progress)
            task_actions.addWidget(self.task_approve_button)
            task_actions.addWidget(self.task_cancel_button)
            task_actions.addWidget(self.task_run_button)
            tasks_layout.addLayout(task_actions)
            tabs.addTab(tasks_page, "Tasks")

            learning_page = QWidget()
            learning_layout = QVBoxLayout(learning_page)
            learning_layout.addWidget(QLabel(
                "Yuki can learn from structured task outcomes only. It never copies prompts, "
                "responses, task results, files or conversation transcripts into this ledger."
            ))
            self.local_learning_toggle = QCheckBox("Allow local learning from task outcomes")
            self.local_learning_toggle.setToolTip(
                "Stores only task category, outcome, strategy identifier and timestamp. "
                "Disabled by default."
            )
            self.local_learning_toggle.toggled.connect(self._set_local_learning)
            learning_layout.addWidget(self.local_learning_toggle)
            self.model_training_toggle = QCheckBox(
                "Mark future signals eligible for separate model-training review"
            )
            self.model_training_toggle.setToolTip(
                "A separate opt-in. This does not create datasets, start training or change model weights."
            )
            self.model_training_toggle.setEnabled(False)
            self.model_training_toggle.toggled.connect(self._set_model_training)
            learning_layout.addWidget(self.model_training_toggle)
            learning_actions = QHBoxLayout()
            learning_refresh = QPushButton("Refresh learning summary")
            learning_refresh.clicked.connect(self._refresh_learning_summary)
            learning_actions.addWidget(learning_refresh)
            learning_delete = QPushButton("Delete my learning data")
            learning_delete.clicked.connect(self._delete_learning_data)
            learning_actions.addWidget(learning_delete)
            learning_layout.addLayout(learning_actions)
            self.learning_status = QLabel("Learning is off. No task outcomes are collected.")
            self.learning_status.setWordWrap(True)
            learning_layout.addWidget(self.learning_status)
            learning_layout.addStretch(1)
            tabs.addTab(learning_page, "Learning")

            backup_page = QWidget()
            backup_layout = QVBoxLayout(backup_page)
            backup_layout.addWidget(QLabel("Create a portable encrypted backup of your Yuki profile, including the configured workspace files."))
            backup_layout.addWidget(QLabel(
                "Choose a new backup file and a passphrase of at least 12 characters. "
                "Yuki cannot recover a lost passphrase."
            ))
            backup_layout.addWidget(QLabel(
                "Account-scoped memory is optional. Only the active authenticated account key can be included; legacy shared memory remains quarantined. "
                "inside the passphrase-encrypted archive and imported into the destination OS keyring."
            ))
            self.backup_path = QLineEdit()
            self.backup_path.setReadOnly(True)
            backup_path_row = QHBoxLayout()
            backup_path_row.addWidget(self.backup_path, 1)
            choose_backup = QPushButton("Choose backup file…")
            choose_backup.clicked.connect(self._choose_backup_path)
            backup_path_row.addWidget(choose_backup)
            backup_layout.addLayout(backup_path_row)
            self.backup_passphrase = QLineEdit()
            self.backup_passphrase.setEchoMode(QLineEdit.Password)
            self.backup_passphrase.setPlaceholderText("Backup passphrase")
            self.backup_confirmation = QLineEdit()
            self.backup_confirmation.setEchoMode(QLineEdit.Password)
            self.backup_confirmation.setPlaceholderText("Confirm backup passphrase")
            backup_layout.addWidget(self.backup_passphrase)
            backup_layout.addWidget(self.backup_confirmation)
            self.include_memory_key = QCheckBox(
                "Include this account's encrypted-memory key (requires the same authenticated account on restore)"
            )
            self.include_memory_key.setChecked(False)
            backup_layout.addWidget(self.include_memory_key)
            self.backup_create_button = QPushButton("Create encrypted backup")
            self.backup_create_button.clicked.connect(self._create_backup)
            backup_layout.addWidget(self.backup_create_button)
            backup_layout.addWidget(QLabel("Restore into a separate, empty folder. The active Yuki profile is never overwritten."))
            self.restore_path = QLineEdit()
            self.restore_path.setReadOnly(True)
            restore_file_row = QHBoxLayout()
            restore_file_row.addWidget(self.restore_path, 1)
            choose_restore = QPushButton("Choose backup…")
            choose_restore.clicked.connect(self._choose_restore_path)
            restore_file_row.addWidget(choose_restore)
            backup_layout.addLayout(restore_file_row)
            self.restore_destination = QLineEdit()
            self.restore_destination.setReadOnly(True)
            restore_destination_row = QHBoxLayout()
            restore_destination_row.addWidget(self.restore_destination, 1)
            choose_destination = QPushButton("Choose empty destination…")
            choose_destination.clicked.connect(self._choose_restore_destination)
            restore_destination_row.addWidget(choose_destination)
            backup_layout.addLayout(restore_destination_row)
            self.restore_passphrase = QLineEdit()
            self.restore_passphrase.setEchoMode(QLineEdit.Password)
            self.restore_passphrase.setPlaceholderText("Backup passphrase")
            backup_layout.addWidget(self.restore_passphrase)
            self.import_memory_key = QCheckBox(
                "Import portable encrypted-memory key into this computer's OS keyring"
            )
            self.import_memory_key.setChecked(False)
            backup_layout.addWidget(self.import_memory_key)
            self.backup_restore_button = QPushButton("Restore profile package into selected folder")
            self.backup_restore_button.clicked.connect(self._restore_backup)
            backup_layout.addWidget(self.backup_restore_button)
            self.backup_status = QLabel("Backup and restore are available after signing in.")
            self.backup_status.setWordWrap(True)
            backup_layout.addWidget(self.backup_status)
            backup_layout.addStretch(1)
            tabs.addTab(backup_page, "Backup & Restore")

            migration_page = QWidget()
            migration_layout = QVBoxLayout(migration_page)
            migration_layout.addWidget(QLabel(
                "Move data from an earlier Yuki installation into a separate, empty folder. "
                "The original data is retained."
            ))
            migration_layout.addWidget(QLabel(
                "Migration does not activate or replace the running profile. "
                "Create an encrypted backup before proceeding."
            ))
            self.migration_source = QLineEdit()
            self.migration_source.setReadOnly(True)
            source_row = QHBoxLayout()
            source_row.addWidget(self.migration_source, 1)
            self.migration_source_button = QPushButton("Choose old data folder…")
            self.migration_source_button.clicked.connect(self._choose_migration_source)
            source_row.addWidget(self.migration_source_button)
            migration_layout.addLayout(source_row)
            self.migration_destination = QLineEdit()
            self.migration_destination.setReadOnly(True)
            destination_row = QHBoxLayout()
            destination_row.addWidget(self.migration_destination, 1)
            self.migration_destination_button = QPushButton("Choose new empty folder…")
            self.migration_destination_button.clicked.connect(self._choose_migration_destination)
            destination_row.addWidget(self.migration_destination_button)
            migration_layout.addLayout(destination_row)
            migration_actions = QHBoxLayout()
            self.migration_preview_button = QPushButton("Preview migration")
            self.migration_preview_button.clicked.connect(self._preview_migration)
            migration_actions.addWidget(self.migration_preview_button)
            self.migration_execute_button = QPushButton("Migrate verified copy")
            self.migration_execute_button.setEnabled(False)
            self.migration_execute_button.clicked.connect(self._execute_migration)
            migration_actions.addWidget(self.migration_execute_button)
            migration_layout.addLayout(migration_actions)
            self.migration_preview_view = QPlainTextEdit()
            self.migration_preview_view.setReadOnly(True)
            self.migration_preview_view.setPlaceholderText(
                "Select source and destination, then preview the migration."
            )
            migration_layout.addWidget(self.migration_preview_view, 1)
            self.migration_status = QLabel("Migration is available after signing in.")
            self.migration_status.setWordWrap(True)
            migration_layout.addWidget(self.migration_status)
            tabs.addTab(migration_page, "Migration")
            self.authenticated_tabs = tabs

            self.pages.addWidget(tabs)

        def _clear_migration_preview(self):
            self.migration_preview = None
            self.migration_execute_button.setEnabled(False)
            self.migration_preview_view.clear()
            self.migration_status.setText("Preview required before migration.")

        def _choose_migration_source(self):
            path = QFileDialog.getExistingDirectory(self, "Choose earlier Yuki data folder")
            if path:
                self.migration_source.setText(path)
                self._clear_migration_preview()

        def _choose_migration_destination(self):
            path = QFileDialog.getExistingDirectory(self, "Choose separate empty destination")
            if path:
                self.migration_destination.setText(path)
                self._clear_migration_preview()

        def _preview_migration(self):
            if self.controller is None or self.busy:
                return
            source = self.migration_source.text().strip()
            destination = self.migration_destination.text().strip()
            if not source or not destination:
                self.migration_status.setText("Choose both a source and destination folder.")
                return
            self.busy = True
            self.migration_preview_button.setEnabled(False)
            self.migration_execute_button.setEnabled(False)
            self.migration_source_button.setEnabled(False)
            self.migration_destination_button.setEnabled(False)
            self.migration_status.setText("Inspecting source files without modifying them…")
            controller = self.controller
            worker = BackupWorker(
                lambda: controller.preview_migration(source, destination)
            )
            worker.signals.finished.connect(self._migration_preview_finished)
            self.pool.start(worker)

        @Slot(object, object)
        def _migration_preview_finished(self, preview: Any, error: Any):
            self.busy = False
            self.migration_preview_button.setEnabled(True)
            self.migration_source_button.setEnabled(True)
            self.migration_destination_button.setEnabled(True)
            if error is not None:
                self.migration_preview = None
                self.migration_status.setText(
                    "Migration preview failed (" + type(error).__name__ + "). No files were changed."
                )
                self.migration_preview_view.clear()
                if isinstance(error, PermissionError):
                    self._return_to_login()
                return
            self.migration_preview = preview
            lines = [
                "READ-ONLY MIGRATION PREVIEW",
                "",
                f"Source: {preview.source}",
                f"Destination: {preview.destination}",
                f"Files: {len(preview.files)}",
                f"Total source size: {preview.total_bytes:,} bytes",
                "",
                "Files to be copied:",
            ]
            lines.extend(f"  • {name}" for name in preview.files[:200])
            if len(preview.files) > 200:
                lines.append(
                    f"  … {len(preview.files) - 200} additional files are not listed in this preview"
                )
            lines.extend([
                "",
                "SQLite databases are snapshotted and integrity-checked.",
                "Other files are SHA-256 verified.",
                "The original source is retained.",
                "The destination must remain empty until migration starts.",
                "Initial safety limits: 20,000 files and 2 GiB total.",
                "For more than 200 files, only the first 200 paths are displayed.",
            ])
            self.migration_preview_view.setPlainText("\
".join(lines))
            self.migration_status.setText(
                "Preview complete. Review the source, destination, size, file count and displayed paths."
            )
            self.migration_execute_button.setEnabled(True)

        def _execute_migration(self):
            if self.controller is None or self.busy or self.migration_preview is None:
                return
            preview = self.migration_preview
            if (
                preview.source != Path(self.migration_source.text()).expanduser().resolve()
                or preview.destination != Path(self.migration_destination.text()).expanduser().resolve()
            ):
                self._clear_migration_preview()
                self.migration_status.setText("Paths changed. Generate a new preview.")
                return
            answer = QMessageBox.warning(
                self, "Confirm Yuki data migration",
                f"Copy {len(preview.files)} files ({preview.total_bytes:,} bytes) "
                f"from the selected source into a separate destination?\
\
"
                "The original data will be retained. Existing destination data will not be overwritten. "
                "This will not replace the currently running Yuki profile.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            source = str(preview.source)
            destination = str(preview.destination)
            controller = self.controller
            self.busy = True
            self.migration_preview_button.setEnabled(False)
            self.migration_execute_button.setEnabled(False)
            self.migration_source_button.setEnabled(False)
            self.migration_destination_button.setEnabled(False)
            self.migration_status.setText("Copying, verifying and publishing migrated data…")
            worker = BackupWorker(
                lambda: controller.migrate_data(source, destination)
            )
            worker.signals.finished.connect(self._migration_finished)
            self.pool.start(worker)

        @Slot(object, object)
        def _migration_finished(self, result: Any, error: Any):
            self.busy = False
            self.migration_preview_button.setEnabled(True)
            self.migration_source_button.setEnabled(True)
            self.migration_destination_button.setEnabled(True)
            self.migration_execute_button.setEnabled(False)
            if error is not None:
                self.migration_preview = None
                self.migration_status.setText(
                    "Migration failed (" + type(error).__name__ + "). "
                    "The original source was retained; review the destination before retrying."
                )
                if isinstance(error, PermissionError):
                    self._return_to_login()
                return
            self.migration_preview = None
            self.migration_status.setText(
                f"Migration verified: {len(result['files'])} files. "
                f"Destination: {self.migration_destination.text()}. "
                "Original source retained."
            )
            self.migration_preview_view.appendPlainText(
                "\
\
MIGRATION COMPLETE — verified manifest written to destination."
            )

        def _choose_backup_path(self):
            path, _ = QFileDialog.getSaveFileName(
                self, "Create Yuki backup", "Yuki-backup.yukibak",
                "Yuki encrypted backup (*.yukibak);;All files (*)",
            )
            if path:
                self.backup_path.setText(path)

        def _choose_restore_path(self):
            path, _ = QFileDialog.getOpenFileName(
                self, "Select Yuki backup", "",
                "Yuki encrypted backup (*.yukibak);;All files (*)",
            )
            if path:
                self.restore_path.setText(path)

        def _choose_restore_destination(self):
            path = QFileDialog.getExistingDirectory(self, "Choose an empty restore folder")
            if path:
                self.restore_destination.setText(path)

        def _run_backup_operation(self, operation, label):
            if self.controller is None or self.busy:
                return
            self.busy = True
            self.backup_create_button.setEnabled(False)
            self.backup_restore_button.setEnabled(False)
            self.backup_status.setText(label)
            worker = BackupWorker(operation)
            worker.signals.finished.connect(self._backup_finished)
            self.pool.start(worker)

        def _create_backup(self):
            if self.controller is None:
                return
            destination = self.backup_path.text().strip()
            passphrase = self.backup_passphrase.text()
            confirmation = self.backup_confirmation.text()
            self.backup_passphrase.clear()
            self.backup_confirmation.clear()
            if not destination:
                self.backup_status.setText("Choose a new backup file first.")
                return
            if len(passphrase) < 12 or len(passphrase) > 1024:
                self.backup_status.setText("Passphrase must contain 12-1024 characters.")
                return
            if passphrase != confirmation:
                self.backup_status.setText("Passphrases do not match. Nothing was written.")
                return
            answer = QMessageBox.question(
                self, "Create encrypted backup",
                "Yuki will create an encrypted copy of its local profile. "
                + ("Account-scoped memory will be included only with its authenticated account key; legacy profile-wide memory remains excluded. " if self.include_memory_key.isChecked() else "If account memory exists, backup will be refused unless its key is explicitly included. ")
                + "Keep the passphrase safe; it cannot be recovered. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            controller = self.controller
            include_memory_key = self.include_memory_key.isChecked()
            self._run_backup_operation(
                lambda: controller.create_backup(
                    destination, passphrase,
                    include_memory_key=include_memory_key,
                ),
                "Creating and verifying encrypted backup…",
            )

        def _restore_backup(self):
            if self.controller is None:
                return
            backup = self.restore_path.text().strip()
            destination = self.restore_destination.text().strip()
            passphrase = self.restore_passphrase.text()
            self.restore_passphrase.clear()
            if not backup or not destination or not passphrase:
                self.backup_status.setText("Choose a backup, an empty destination, and its passphrase.")
                return
            answer = QMessageBox.warning(
                self, "Restore backup",
                "Restore will create a separate YUKI_HOME package with .yuki/ profile data and workspace/ files. "
                "To use it later, configure YUKI_HOME to the selected folder and point the workspace at its workspace/ child. "
                + ("If the archive contains account-scoped memory, its key is imported only for the same authenticated actor ID; a different local identity is rejected. " if self.import_memory_key.isChecked() else "Encrypted memory will not be unlocked by this restore. ")
                + "The running profile is unchanged. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            controller = self.controller
            import_memory_key = self.import_memory_key.isChecked()
            self._run_backup_operation(
                lambda: controller.restore_backup(
                    backup, destination, passphrase,
                    import_memory_key=import_memory_key,
                ),
                "Authenticating and restoring backup into the selected folder…",
            )

        @Slot(object, object)
        def _backup_finished(self, result: Any, error: Any):
            self.busy = False
            self.backup_create_button.setEnabled(True)
            self.backup_restore_button.setEnabled(True)
            if error is not None:
                self.backup_status.setText(
                    "Backup operation failed (" + type(error).__name__ + "). "
                    "No existing profile data was overwritten."
                )
                if isinstance(error, PermissionError):
                    self._return_to_login()
                return
            if "path" in result:
                self.backup_status.setText(
                    f"Encrypted backup verified: {result['file_count']} files, "
                    f"{result['size_bytes']} bytes. Output: {result['path']}"
                    + (" Portable memory key included." if result.get("memory_key_included") else " Memory remains tied to the source OS keyring.")
                )
            else:
                self.backup_status.setText(
                    f"Restore verified: {result['file_count']} files, "
                    f"{result['size_bytes']} bytes. Destination: {result['destination']}"
                    + (" Portable memory key imported." if result.get("memory_key_imported") else "")
                )

        def _initialize(self):
            try:
                (
                    self.auth, self.sessions, self.provider,
                    self.coordinator, self.runtime, self.worker_supervisor, self.lifecycle,
                    self.learning_service,
                ) = _build_services()
                identity = self.sessions.current_identity()
                if identity is not None:
                    self._open_session(identity)
            except Exception as exc:
                startup_cleanup_failures = getattr(
                    exc, "yuki_cleanup_failures", (),
                )
                self._startup_cleanup_failures = startup_cleanup_failures
                cleanup_error = _cleanup_failed_desktop_initialization(
                    self.lifecycle, self.sessions, self.controller,
                )
                self.login_button.setEnabled(False)
                from core.sqlite_recovery import (
                    SQLiteRecoveryRequired, format_sqlite_recovery_report,
                )
                if isinstance(exc, SQLiteRecoveryRequired):
                    self.login_status.setText(format_sqlite_recovery_report(exc.report))
                else:
                    message = (
                        "Desktop setup is unavailable (" + type(exc).__name__ + "). "
                        "Check the OS credential store and local configuration."
                    )
                    if cleanup_error is not None:
                        message += (
                            " Cleanup is incomplete (" + type(cleanup_error).__name__
                            + "); close Yuki to retry safe shutdown."
                        )
                    if startup_cleanup_failures:
                        message += (
                            " Startup resource cleanup is incomplete ("
                            + str(len(startup_cleanup_failures))
                            + " resource(s)); restart after resolving the local resource error."
                        )
                    self.login_status.setText(message)

        def _login(self):
            if self.sessions is None:
                return
            self.login_button.setEnabled(False)
            username = self.username.text().strip()
            password = self.password.text()
            self.password.clear()
            identity = None
            try:
                identity = self.sessions.login(username, password)
                self._open_session(identity)
            except Exception as exc:
                if identity is not None:
                    # _open_session can fail after the durable chat controller
                    # has been composed. Revoke through that controller first
                    # so its conversation store and specialist bridge are not
                    # orphaned by a direct session-manager logout.
                    self._return_to_login()
                if self.controller is None:
                    self.login_status.setText(
                        "Sign-in failed (" + type(exc).__name__ + "). Check your credentials "
                        "and the operating-system credential store."
                    )
            finally:
                self.login_button.setEnabled(True)

        def _open_session(self, identity):
            # A fresh authenticated session restores the chat controls and tabs
            # after any prior fail-closed cleanup-retry state.
            for index in range(self.authenticated_tabs.count()):
                self.authenticated_tabs.setTabEnabled(index, True)
            for widget in (
                self.memory_toggle, self.transcript, self.message, self.send_button,
                self.voice_checkbox, self.voice_status,
                self.spoken_replies_checkbox, self.speech_stop_button,
            ):
                widget.setEnabled(True)
            if self.voice_session is not None:
                _close_voice_session(self.voice_session, self.voice_status)
            self.voice_session = None
            self.voice_checkbox.blockSignals(True)
            self.voice_checkbox.setChecked(False)
            self.voice_checkbox.blockSignals(False)
            self.voice_button.setEnabled(False)
            self.voice_stop_button.setEnabled(False)
            if self.speech_session is not None:
                try:
                    self.speech_session.close()
                except Exception as exc:
                    # A stale audio backend must not block a new authenticated
                    # session from being initialized.
                    self.chat_status.setText(
                        "Warning: previous speech session cleanup failed ("
                        + type(exc).__name__ + ")."
                    )
            self.speech_session = None
            self.spoken_replies_checkbox.blockSignals(True)
            self.spoken_replies_checkbox.setChecked(False)
            self.spoken_replies_checkbox.blockSignals(False)
            self.spoken_replies_checkbox.setEnabled(True)
            self.speech_stop_button.setEnabled(False)
            self.voice_status.setText("Microphone off. Spoken replies off. No background listening.")
            self.logout_button.setText("Sign out")
            config = load_config()
            memory = create_desktop_memory(self.sessions.keyring, actor_id=identity.actor_id)
            context = build_desktop_context(
                authenticate=self.sessions.current_identity,
                provider=self.provider,
                memory=memory,
                session=ConversationSession(self.provider),
                agent_coordinator=self.coordinator,
                task_runtime=self.runtime,
            )
            if context.identity != identity:
                raise DesktopStartupError("The authenticated desktop session changed.")
            specialist_controller = DesktopCompanionController(
                context.application, context.identity, self.sessions,
                workspace_path=resolve_workspace_path(config["workspace"]),
                worker_supervisor=self.worker_supervisor,
                skill_install_approval_store=LocalSkillInstallApprovalStore(
                    desktop_data_root() / "skill-install-approvals.sqlite3"
                ),
            )
            # Durable chat uses the canonical owner-scoped conversation runtime.
            # The existing specialist controller remains the authority for task
            # approvals, backups, restore and migration during this cutover.
            from ui.desktop.shared_desktop_composition import build_shared_desktop_controller
            self.controller = build_shared_desktop_controller(
                config,
                provider=self.provider,
                identity=context.identity,
                sessions=self.sessions,
                specialist_controller=specialist_controller,
                memory=context.application.memory,
            )
            self.identity_label.setText("Signed in · " + identity.actor_id[:12])
            self.memory_toggle.setChecked(False)
            self._load_learning_consent(identity)
            self.transcript.clear()
            self.chat_status.setText("Connected to your configured provider.")
            self.pages.setCurrentIndex(1)
            self._refresh_specialists()
            self._refresh_installed_skills()
            self._refresh_tasks()
            self.message.setFocus()

        def _clear_remote_skill_preview(self):
            self._skill_preview_request_id += 1
            if self._skill_preview_busy:
                self._skill_preview_busy = False
                self.busy = False
                self.skill_preview_button.setEnabled(True)
            self.skill_preview_state = None
            self.skill_install_button.setEnabled(False)
            self.skill_preview_view.clear()

        def _preview_remote_skill(self):
            if self.controller is None or self.busy:
                return
            repository = self.skill_repository_input.text().strip()
            commit = self.skill_commit_input.text().strip()
            skill_path = self.skill_path_input.text().strip()
            if not repository or not commit or not skill_path:
                self.skill_status.setText("Enter a repository, full immutable commit SHA and selected skill directory.")
                return
            self._clear_remote_skill_preview()
            self.busy = True
            self._skill_preview_busy = True
            self.skill_preview_button.setEnabled(False)
            self.skill_status.setText("Fetching the pinned Git tree and verifying every supported resource…")
            controller = self.controller
            request_id = self._skill_preview_request_id
            worker = BackupWorker(
                lambda: controller.preview_remote_skill(repository, commit, skill_path)
            )
            worker.signals.finished.connect(
                lambda result, error, request_id=request_id:
                    self._remote_skill_preview_finished(result, error, request_id)
            )
            self.pool.start(worker)

        @Slot(object, object)
        def _remote_skill_preview_finished(
            self, result: Any, error: Any, request_id: int,
        ):
            if request_id != self._skill_preview_request_id:
                # A newer input/session transition owns the UI state now.
                # Never clear its busy flag or re-enable controls from this worker.
                return
            self._skill_preview_busy = False
            self.busy = False
            self.skill_preview_button.setEnabled(True)
            if error is not None:
                self._clear_remote_skill_preview()
                self.skill_status.setText(
                    "Remote skill preview failed closed (" + type(error).__name__ + "). No files were installed."
                )
                if isinstance(error, PermissionError):
                    self._return_to_login()
                return
            preview, verified_tree = result
            self.skill_preview_state = (preview, verified_tree)
            lines = [
                "VERIFIED REMOTE SKILL PREVIEW",
                "",
                "Repository: " + preview.repository,
                "Immutable commit: " + preview.commit,
                "Selected path: " + preview.skill_path,
                "Complete tree: " + str(preview.tree_complete),
                "Supported resources: " + str(len(preview.resources)),
                "Total bytes: " + str(preview.total_bytes),
                "",
                "Resources:",
            ]
            lines.extend(
                "  " + resource.path + " · " + str(resource.size) + " bytes · " + resource.sha
                for resource in preview.resources[:128]
            )
            if len(preview.resources) > 128:
                lines.append(
                    "  … " + str(len(preview.resources) - 128)
                    + " additional resources omitted from this preview display."
                )
            lines.extend([
                "",
                "Every listed blob was verified against the pinned Git tree.",
                "No files have been written. Installation requires a separate confirmation.",
                "Installed content remains untrusted and cannot execute scripts or install dependencies.",
            ])
            self.skill_preview_view.setPlainText("\n".join(lines))
            self.skill_install_button.setEnabled(True)
            self.skill_status.setText("Preview verified. Review the repository, commit, path and resource list before installing.")

        def _install_previewed_skill(self):
            if self.controller is None or self.busy or self.skill_preview_state is None:
                return
            preview, verified_tree = self.skill_preview_state
            answer = QMessageBox.warning(
                self, "Approve and install Agent Skill",
                "Install this exact verified skill version?\n\n"
                + preview.repository + "\n" + preview.commit + "\n"
                + preview.skill_path + "\n"
                + str(len(preview.resources)) + " resources · "
                + str(preview.total_bytes) + " bytes\n\n"
                + "This does not enable execution. Imported content remains untrusted.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            self.busy = True
            self.skill_install_button.setEnabled(False)
            self.skill_preview_button.setEnabled(False)
            for field in (
                self.skill_repository_input, self.skill_commit_input, self.skill_path_input,
            ):
                field.setEnabled(False)
            self.skill_status.setText("Consuming one-time owner approval and publishing the immutable skill version…")
            controller = self.controller
            def install():
                token = controller.approve_installed_skill_update(
                    verified_tree, confirmed=True,
                )
                return controller.update_installed_skill(
                    verified_tree, approval_token=token, confirmed=True,
                )
            worker = BackupWorker(install)
            worker.signals.finished.connect(self._remote_skill_install_finished)
            self.pool.start(worker)

        @Slot(object, object)
        def _remote_skill_install_finished(self, result: Any, error: Any):
            self.busy = False
            self.skill_preview_button.setEnabled(True)
            for field in (
                self.skill_repository_input, self.skill_commit_input, self.skill_path_input,
            ):
                field.setEnabled(True)
            if error is not None:
                self._clear_remote_skill_preview()
                self.skill_status.setText(
                    "Skill installation failed (" + type(error).__name__ + "). The approval cannot be replayed."
                )
                if isinstance(error, PermissionError):
                    self._return_to_login()
                return
            self._clear_remote_skill_preview()
            self._refresh_installed_skills()
            self.skill_status.setText(
                "Verified skill version installed as untrusted data. Runtime execution remains disabled."
            )

        def _refresh_installed_skills(self):
            self.installed_skill_list.clear()
            self.installed_skill_details.clear()
            if self.controller is None:
                self.skill_status.setText("Sign in to inspect installed desktop skills.")
                return
            try:
                records = self.controller.list_installed_skills()
                for record in records:
                    item = QListWidgetItem(
                        record.repository + " · " + record.skill_path
                        + " · " + record.commit[:12]
                    )
                    item.setData(Qt.ItemDataRole.UserRole, record.install_id)
                    self.installed_skill_list.addItem(item)
                self.skill_status.setText(
                    str(len(records)) + " verified installed desktop skill version(s). "
                    "All remain untrusted and non-executable."
                )
            except Exception as exc:
                self.skill_status.setText(
                    "Installed skill inventory unavailable (" + type(exc).__name__ + ")."
                )

        def _inspect_installed_skill(self):
            item = self.installed_skill_list.currentItem()
            if self.controller is None or item is None:
                return
            install_id = item.data(Qt.ItemDataRole.UserRole)
            try:
                record = self.controller.inspect_installed_skill(install_id)
                self.installed_skill_details.setPlainText(
                    "Repository: " + record.repository
                    + "\nCommit: " + record.commit
                    + "\nSkill path: " + record.skill_path
                    + "\nTrust state: installed_untrusted"
                    + "\nInstalled at: " + record.installed_at
                    + "\nResources: " + str(record.resource_count)
                    + "\nTotal bytes: " + str(record.total_bytes)
                    + "\nTree SHA-256: " + record.tree_digest
                )
                self.skill_status.setText("Skill provenance and resource integrity verified.")
            except Exception as exc:
                self.installed_skill_details.clear()
                self.skill_status.setText(
                    "Skill inspection failed closed (" + type(exc).__name__ + ")."
                )

        def _remove_installed_skill(self):
            item = self.installed_skill_list.currentItem()
            if self.controller is None or item is None:
                return
            install_id = item.data(Qt.ItemDataRole.UserRole)
            answer = QMessageBox.question(
                self, "Remove installed skill",
                "Remove this exact installed skill version? This cannot be undone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            try:
                self.controller.remove_installed_skill(install_id, confirmed=True)
                self._refresh_installed_skills()
                self.skill_status.setText("The selected installed skill version was removed.")
            except Exception as exc:
                self.skill_status.setText(
                    "Skill removal failed (" + type(exc).__name__ + ")."
                )

        def _load_learning_consent(self, identity):
            if self.learning_service is None:
                return
            try:
                consent = self.learning_service.get_consent(identity.actor_id)
                self.local_learning_toggle.blockSignals(True)
                self.model_training_toggle.blockSignals(True)
                self.local_learning_toggle.setChecked(consent["local_learning"])
                self.model_training_toggle.setChecked(consent["model_training"])
                self.model_training_toggle.setEnabled(consent["local_learning"])
                self.local_learning_toggle.blockSignals(False)
                self.model_training_toggle.blockSignals(False)
                self._refresh_learning_summary()
            except Exception as exc:
                self.learning_status.setText(
                    "Learning consent is unavailable; collection remains disabled ("
                    + type(exc).__name__ + ")."
                )

        def _set_local_learning(self, enabled: bool):
            identity = self.sessions.current_identity() if self.sessions else None
            if identity is None or self.learning_service is None:
                return
            try:
                training = self.model_training_toggle.isChecked() if enabled else False
                self.learning_service.set_consent(
                    identity.actor_id, local_learning=enabled,
                    model_training=training, confirm=True,
                )
                if not enabled:
                    self.model_training_toggle.blockSignals(True)
                    self.model_training_toggle.setChecked(False)
                    self.model_training_toggle.blockSignals(False)
                self.model_training_toggle.setEnabled(enabled)
                self.learning_status.setText(
                    "Local learning enabled. Only structured task outcomes are recorded."
                    if enabled else "Local learning disabled. No new task outcomes are collected."
                )
                self._refresh_learning_summary()
            except Exception as exc:
                self._load_learning_consent(identity)
                QMessageBox.warning(
                    self, "Learning consent unavailable",
                    "The learning setting could not be changed (" + type(exc).__name__ + ").",
                )

        def _set_model_training(self, enabled: bool):
            identity = self.sessions.current_identity() if self.sessions else None
            if identity is None or self.learning_service is None:
                return
            if enabled and not self.local_learning_toggle.isChecked():
                self.model_training_toggle.blockSignals(True)
                self.model_training_toggle.setChecked(False)
                self.model_training_toggle.blockSignals(False)
                return
            try:
                self.learning_service.set_consent(
                    identity.actor_id,
                    local_learning=self.local_learning_toggle.isChecked(),
                    model_training=enabled, confirm=True,
                )
                self.learning_status.setText(
                    "Future signals are marked eligible for separate model-training review. "
                    "No training job is started."
                    if enabled else "Model-training eligibility is off."
                )
                self._refresh_learning_summary()
            except Exception as exc:
                self._load_learning_consent(identity)
                QMessageBox.warning(
                    self, "Learning consent unavailable",
                    "The learning setting could not be changed (" + type(exc).__name__ + ").",
                )

        def _refresh_learning_summary(self):
            identity = self.sessions.current_identity() if self.sessions else None
            if identity is None or self.learning_service is None:
                return
            try:
                summary = self.learning_service.summary(identity.actor_id)
                outcomes = summary.get("by_outcome", {})
                self.learning_status.setText(
                    "Local learning: "
                    + ("on" if self.local_learning_toggle.isChecked() else "off")
                    + " · Model-training eligibility: "
                    + ("on" if self.model_training_toggle.isChecked() else "off")
                    + " · Signals: " + str(summary.get("total", 0))
                    + " · Success: " + str(outcomes.get("success", 0))
                    + " · Failure: " + str(outcomes.get("failure", 0))
                    + " · Corrected: " + str(outcomes.get("user_corrected", 0))
                )
            except Exception as exc:
                self.learning_status.setText(
                    "Learning summary unavailable (" + type(exc).__name__ + ")."
                )

        def _delete_learning_data(self):
            identity = self.sessions.current_identity() if self.sessions else None
            if identity is None or self.learning_service is None:
                return
            answer = QMessageBox.question(
                self, "Delete learning data",
                "Delete all structured learning signals for this account? This cannot be undone.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            try:
                self.learning_service.delete_all(identity.actor_id)
                self._refresh_learning_summary()
                self.chat_status.setText("Your learning data was deleted.")
            except Exception as exc:
                QMessageBox.warning(
                    self, "Learning deletion failed",
                    "Learning data could not be deleted (" + type(exc).__name__ + ").",
                )

        def _set_memory_context(self, enabled: bool):
            if self.controller is None:
                return
            try:
                self.controller.set_memory_context(enabled)
                self.chat_status.setText(
                    "Saved-memory context enabled for this session."
                    if enabled else "Saved-memory context disabled."
                )
            except Exception as exc:
                self.memory_toggle.blockSignals(True)
                self.memory_toggle.setChecked(False)
                self.memory_toggle.blockSignals(False)
                self.chat_status.setText("Session unavailable (" + type(exc).__name__ + ").")
                self._return_to_login()

        def _refresh_specialists(self):
            if self.controller is None:
                return
            try:
                self.specialist_list.clear()
                for specialist in self.controller.list_specialists():
                    capabilities = ", ".join(specialist.get("capabilities", ()))
                    status = "enabled" if specialist.get("enabled") else "disabled"
                    item = QListWidgetItem(
                        f'{specialist.get("name", "Specialist")} '
                        f'[{specialist.get("agent_id", "")}] — {status}\
'
                        f'Capabilities: {capabilities}'
                    )
                    self.specialist_list.addItem(item)
            except Exception as exc:
                self.chat_status.setText("Specialist catalog unavailable (" + type(exc).__name__ + ").")
                if isinstance(exc, PermissionError):
                    self._return_to_login()

        def _propose_plan(self):
            if self.controller is None or self.busy:
                return
            goal = self.plan_goal.text().strip()
            if not goal:
                self.plan_details.setPlainText("Enter a goal before requesting a plan.")
                return
            self.busy = True
            self.plan_propose_button.setEnabled(False)
            self.plan_dispatch_button.setEnabled(False)
            self.plan_details.setPlainText("Yuki is preparing a proposal…")
            worker = PlanWorker(self.controller, goal)
            worker.signals.finished.connect(self._plan_finished)
            self.pool.start(worker)

        @Slot(object, object)
        def _plan_finished(self, plan: Any, error: Any):
            self.busy = False
            self.plan_propose_button.setEnabled(True)
            if error is not None:
                self.plan_details.setPlainText(
                    "Plan proposal failed (" + type(error).__name__ + ")."
                )
                if isinstance(error, PermissionError):
                    self._return_to_login()
                return
            self.current_plan = plan
            lines = [f"Plan ID: {plan.plan_id}", "", "Review each proposed subtask:"]
            for task in plan.subtasks:
                lines.extend([
                    f"• {task.subtask_id} → {task.agent_id}",
                    f"  {task.description}",
                    f"  Capabilities: {', '.join(task.required_capabilities)}",
                    f"  Permissions: {', '.join(task.required_permissions) or 'none declared'}",
                    f"  Dependencies: {', '.join(task.depends_on) or 'none'}",
                    f"  Approval required: {'yes' if task.requires_approval else 'no'}",
                    f"  Status: {task.status}",
                    "",
                ])
            self.plan_details.setPlainText("\
".join(lines))
            self.plan_dispatch_button.setEnabled(
                bool(plan.subtasks) and all(task.status == "pending" for task in plan.subtasks)
            )
            self.plan_cancel_button.setEnabled(True)

        def _dispatch_plan(self):
            if self.controller is None or self.current_plan is None or self.busy:
                return
            answer = QMessageBox.question(
                self, "Dispatch plan",
                "Dispatch this reviewed plan? This queues eligible tasks but does not start workers.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            try:
                plan = self.controller.dispatch_agent_plan(self.current_plan.plan_id)
                self.current_plan = plan
                self._plan_finished(plan, None)
                self.plan_dispatch_button.setEnabled(False)
                self._refresh_tasks()
            except Exception as exc:
                QMessageBox.warning(self, "Dispatch failed", "The plan was not dispatched (" + type(exc).__name__ + ").")

        def _cancel_plan(self):
            if self.controller is None or self.current_plan is None:
                return
            answer = QMessageBox.question(
                self, "Cancel plan",
                "Cancel this plan and its pending/dispatched subtasks?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            try:
                self.current_plan = self.controller.cancel_agent_plan(self.current_plan.plan_id)
                self._plan_finished(self.current_plan, None)
                self.plan_dispatch_button.setEnabled(False)
                self.plan_cancel_button.setEnabled(False)
                self._refresh_tasks()
            except Exception as exc:
                QMessageBox.warning(self, "Cancellation failed", "The plan could not be cancelled (" + type(exc).__name__ + ").")

        def _run_worker_cycle(self):
            if self.controller is None or getattr(self, "_task_cycle_worker", None) is not None:
                return
            self.task_run_button.setEnabled(False)
            self.chat_status.setText("Running one bounded cycle of approved tasks…")
            worker = TaskCycleWorker(self.controller)
            worker.signals.finished.connect(self._task_cycle_finished)
            self._task_cycle_worker = worker
            self.pool.start(worker)

        def _task_cycle_finished(self, report, error):
            self._task_cycle_worker = None
            self.task_run_button.setEnabled(self.controller is not None)
            if error is not None:
                self.chat_status.setText(
                    "Worker cycle failed safely (" + type(error).__name__ + ")."
                )
                if isinstance(error, PermissionError):
                    self._return_to_login()
                return
            self.chat_status.setText(
                f"Worker cycle complete: {report.processed_count} processed, "
                f"{report.succeeded_count} succeeded, {report.failed_count} failed, "
                f"{len(report.recovered_task_ids)} recovered."
            )
            self._refresh_tasks()

        def _refresh_tasks(self):
            if self.controller is None:
                return
            try:
                self.task_list.clear()
                for task in self.controller.list_tasks(limit=50):
                    item = QListWidgetItem(
                        f"{task.name} — {task.state} — v{task.version} — "
                        f"{task.task_id}\
Updated: {task.updated_at}"
                    )
                    item.setData(256, (task.task_id, task.name, task.state, task.version))
                    self.task_list.addItem(item)
                self._update_task_actions()
            except Exception as exc:
                self.chat_status.setText("Task list unavailable (" + type(exc).__name__ + ").")
                if isinstance(exc, PermissionError):
                    self._return_to_login()

        def _update_task_actions(self, *_args):
            item = self.task_list.currentItem()
            if item is None:
                self.task_approve_button.setEnabled(False)
                self.task_cancel_button.setEnabled(False)
                return
            _task_id, _name, state, _version = item.data(256)
            self.task_approve_button.setEnabled(state == "waiting_approval")
            self.task_cancel_button.setEnabled(state in {"queued", "waiting_approval", "running"})

        def _show_selected_progress(self):
            if self.controller is None:
                return
            item = self.task_list.currentItem()
            if item is None:
                return
            task_id, name, state, version = item.data(256)
            try:
                updates = self.controller.task_progress(task_id, after_sequence=0, limit=50)
                if not updates:
                    self.task_progress_view.setPlainText("No progress events recorded yet.")
                    return
                lines = [
                    f"{update.sequence}. {update.kind}: {update.message}"
                    + (f" ({update.percent}%)" if update.percent is not None else "")
                    for update in updates
                ]
                self.task_progress_view.setPlainText("\
".join(lines))
            except Exception as exc:
                self.task_progress_view.setPlainText(
                    "Task progress unavailable (" + type(exc).__name__ + ")."
                )
                if isinstance(exc, PermissionError):
                    self._return_to_login()

        def _review_and_approve_task(self):
            if self.controller is None:
                return
            item = self.task_list.currentItem()
            if item is None:
                return
            task_id, name, state, version = item.data(256)
            if state != "waiting_approval":
                QMessageBox.information(
                    self, "Approval unavailable",
                    "Only tasks explicitly waiting for approval can be approved."
                )
                return
            try:
                task = self.controller.get_task(task_id)
            except Exception as exc:
                QMessageBox.warning(
                    self, "Task review unavailable",
                    "The task definition could not be loaded (" + type(exc).__name__ + ")."
                )
                if isinstance(exc, PermissionError):
                    self._return_to_login()
                return
            if task.state != "waiting_approval" or task.version != version:
                QMessageBox.warning(
                    self, "Task changed",
                    "This task changed since the list was loaded. Refresh and review the latest version."
                )
                self._refresh_tasks()
                return

            lines = [
                "Review the exact stored workflow definition before approving.",
                "",
                f"Task: {task.name}",
                f"Task ID: {task.task_id}",
                f"State: {task.state}",
                f"Version: {task.version}",
                "",
            ]
            for index, step in enumerate(task.steps, start=1):
                lines.extend([
                    f"STEP {index}: {step.get('name', 'unnamed')}",
                    f"Action: {step.get('action', 'unspecified')}",
                    f"Argument: {step.get('argument', '')!r}",
                    f"Requires approval: {step.get('requires_approval', True)}",
                    "Required permissions: "
                    + (", ".join(step.get("required_permissions", ())) or "none declared"),
                    "",
                ])
            lines.extend([
                "Approval authorizes this exact workflow definition for the current session.",
                "It does not itself start a worker. A separate authorized worker is required.",
                "",
                "Do not approve if an action, argument, target, or permission is unexpected.",
            ])
            dialog = QDialog(self)
            dialog.setWindowTitle("Review task approval")
            dialog.setMinimumSize(640, 480)
            layout = QVBoxLayout(dialog)
            review = QPlainTextEdit()
            review.setReadOnly(True)
            review.setPlainText("\
".join(lines))
            layout.addWidget(review, 1)
            buttons = QDialogButtonBox(
                QDialogButtonBox.Ok | QDialogButtonBox.Cancel
            )
            buttons.button(QDialogButtonBox.Ok).setText("Approve exact task")
            buttons.button(QDialogButtonBox.Ok).setEnabled(True)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            if dialog.exec() != QDialog.Accepted:
                return
            try:
                self.controller.approve_task(task_id, expected_version=version)
                QMessageBox.information(
                    self, "Task approved",
                    "Approval was recorded for this task version and current session. "
                    "No worker was started."
                )
                self._refresh_tasks()
            except Exception as exc:
                QMessageBox.warning(
                    self, "Approval failed",
                    "The task was not approved (" + type(exc).__name__ + "). "
                    "It may have changed; refresh and review again."
                )
                self._refresh_tasks()

        def _cancel_selected_task(self):
            if self.controller is None:
                return
            item = self.task_list.currentItem()
            if item is None:
                return
            task_id, name, state, version = item.data(256)
            answer = QMessageBox.question(
                self, "Cancel task",
                f"Cancel task '{name}'?\
ID: {task_id}\
State: {state}\
Version: {version}",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            try:
                self.controller.cancel_task(task_id, expected_version=version)
                self._refresh_tasks()
            except Exception as exc:
                QMessageBox.warning(
                    self, "Task not cancelled",
                    "The task changed or could not be cancelled (" + type(exc).__name__ + "). Refresh and review it again."
                )

        def _set_voice_enabled(self, enabled: bool):
            if not enabled:
                session = self.voice_session
                self.voice_session = None
                cleanup_failed = _retire_voice_session(session, self.voice_status)
                self.voice_button.setEnabled(False)
                self.voice_stop_button.setEnabled(False)
                if not cleanup_failed:
                    self.voice_status.setText("Microphone off. No background listening.")
                return
            answer = QMessageBox.question(
                self, "Enable microphone for this session",
                "Yuki will access the microphone only after you press Speak. "
                "Each capture is limited to five seconds and can be stopped. "
                "Audio is held temporarily for local transcription and then removed. "
                "The first use may download the local speech-recognition model. "
                "This does not enable wake-word or background listening. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                self.voice_checkbox.blockSignals(True)
                self.voice_checkbox.setChecked(False)
                self.voice_checkbox.blockSignals(False)
                return
            try:
                from voice.session import VoiceSession
                self.voice_session = VoiceSession(enabled=True)
                self.voice_button.setEnabled(self.controller is not None and not self.busy)
                self.voice_status.setText(
                    "Microphone permission enabled for this session. Press Speak to start a five-second capture."
                )
            except Exception as exc:
                self.voice_session = None
                self.voice_checkbox.blockSignals(True)
                self.voice_checkbox.setChecked(False)
                self.voice_checkbox.blockSignals(False)
                self.voice_status.setText("Voice setup unavailable (" + type(exc).__name__ + ").")

        def _set_spoken_replies_enabled(self, enabled: bool):
            if not enabled:
                session = self.speech_session
                self.speech_session = None
                cleanup_failed = _retire_speech_session(
                    session, playback_active=self.speech_worker is not None,
                    status_label=self.voice_status,
                )
                self.speech_stop_button.setEnabled(False)
                if self.speech_worker is None and self.controller is not None:
                    self.send_button.setEnabled(not self.busy)
                    self.message.setEnabled(not self.busy)
                if cleanup_failed:
                    return
                self.voice_status.setText("Spoken replies off. Microphone permission is independent.")
                return
            if self.controller is None:
                self.spoken_replies_checkbox.blockSignals(True)
                self.spoken_replies_checkbox.setChecked(False)
                self.spoken_replies_checkbox.blockSignals(False)
                return
            answer = QMessageBox.question(
                self, "Enable spoken replies",
                "Yuki will speak its text replies using the configured local TTS backend. "
                "Speech is generated on this device and runs in a background worker. "
                "No microphone access or background listening is enabled by this setting. "
                "You can stop playback or disable spoken replies at any time. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                self.spoken_replies_checkbox.blockSignals(True)
                self.spoken_replies_checkbox.setChecked(False)
                self.spoken_replies_checkbox.blockSignals(False)
                return
            try:
                from voice.desktop_output import create_desktop_voice_output
                self.speech_session = create_desktop_voice_output(load_config())
                self.speech_session.enable()
                self.voice_status.setText(
                    "Spoken replies enabled for this sign-in session. "
                    "Microphone permission remains separate."
                )
            except Exception as exc:
                self.speech_session = None
                self.spoken_replies_checkbox.blockSignals(True)
                self.spoken_replies_checkbox.setChecked(False)
                self.spoken_replies_checkbox.blockSignals(False)
                self.voice_status.setText(
                    "Spoken replies unavailable (" + type(exc).__name__ + ")."
                )

        def _stop_spoken_reply(self):
            session = self.speech_session
            if session is None:
                return
            try:
                session.stop()
                self.speech_stop_button.setEnabled(False)
                self.voice_status.setText("Stopping spoken reply…")
            except Exception as exc:
                self.voice_status.setText(
                    "Speech stop failed (" + type(exc).__name__ + ")."
                )

        def _start_spoken_reply(self, reply: str):
            session = self.speech_session
            if session is None or not session.enabled or not reply.strip():
                return
            if self.speech_worker is not None:
                return
            worker = SpeechWorker(session, reply)
            worker.signals.finished.connect(self._spoken_reply_finished)
            self.speech_worker = worker
            self.speech_stop_button.setEnabled(True)
            self.send_button.setEnabled(False)
            self.message.setEnabled(False)
            self.voice_status.setText("Yuki is speaking. Press Stop speaking to interrupt.")
            self.pool.start(worker)

        @Slot(object, object, object, object)
        def _spoken_reply_finished(
            self, result: Any, error: Any, captured_session: Any, completed_worker: Any,
        ):
            if self.speech_worker is completed_worker:
                self.speech_worker = None
            if captured_session is not self.speech_session:
                # A revoked worker may finish after a later login/session has
                # started. Close its backend only after speak_stream() returns,
                # and never let its callback overwrite a newer worker/UI.
                _close_retired_speech_session(captured_session, self.chat_status)
                if (
                    self.speech_worker is None
                    and self.controller is not None
                    and not self._logout_started
                    and not self._shutdown_started
                ):
                    self.speech_stop_button.setEnabled(False)
                    self.send_button.setEnabled(not self.busy)
                    self.message.setEnabled(not self.busy)
                return
            self.speech_stop_button.setEnabled(False)
            if self.controller is not None and not self._logout_started and not self._shutdown_started:
                self.send_button.setEnabled(not self.busy)
                self.message.setEnabled(not self.busy)
            if error is not None:
                self.voice_status.setText(
                    "Spoken reply stopped or unavailable (" + type(error).__name__ + ")."
                )
            elif result is not None and result.get("interrupted"):
                self.voice_status.setText("Spoken reply interrupted.")
            elif self.speech_session is not None and self.speech_session.enabled:
                self.voice_status.setText("Spoken reply finished.")

        def _start_voice_capture(self):
            if self.controller is None or self.busy or self.voice_session is None:
                return
            if not self.voice_session.enabled:
                self.voice_status.setText("Enable microphone permission before starting a capture.")
                return
            self.busy = True
            self.send_button.setEnabled(False)
            self.message.setEnabled(False)
            self.voice_button.setEnabled(False)
            self.voice_stop_button.setEnabled(True)
            self.voice_status.setText(
                "Microphone active — capture ends within five seconds, then local transcription begins."
            )
            self.chat_status.setText("Voice capture started.")
            worker = VoiceWorker(self.voice_session)
            worker.signals.phase.connect(self._voice_phase_changed)
            worker.signals.finished.connect(self._voice_finished)
            self.pool.start(worker)

        @Slot(str)
        def _voice_phase_changed(self, phase: str):
            if phase == "transcribing":
                self.voice_stop_button.setEnabled(False)
                self.voice_status.setText(
                    "Microphone is off. Transcribing locally; you can still disable voice to discard this result."
                )
                self.chat_status.setText("Transcribing locally. Review the transcript before sending it.")

        def _stop_voice_capture(self):
            if self.voice_session is None or not self.busy:
                return
            self.voice_session.cancel()
            self.voice_stop_button.setEnabled(False)
            self.voice_status.setText("Stopping microphone capture…")

        @Slot(str, object, object)
        def _voice_finished(self, transcript: str, error: Any, captured_session: Any):
            self.busy = False
            self.send_button.setEnabled(True)
            self.message.setEnabled(True)
            self.voice_stop_button.setEnabled(False)
            self.voice_button.setEnabled(
                self.voice_session is not None and self.voice_session.enabled
            )
            # Disabling/replacing a voice session revokes permission and also
            # invalidates any result whose worker completion was already queued.
            if captured_session is not self.voice_session or not captured_session.enabled:
                self.voice_status.setText("Microphone off. The revoked session's transcript was discarded.")
                self.chat_status.setText("Ready")
                return
            if error is not None:
                detail = str(error).strip()[:180] or type(error).__name__
                self.voice_status.setText("Voice capture stopped or failed: " + detail)
                self.chat_status.setText("Ready")
                return
            if not transcript.strip():
                self.voice_status.setText("No speech was recognized. Try again or type a message.")
                self.chat_status.setText("Ready")
                return
            self.message.setText(transcript)
            self.message.setFocus()
            self.voice_status.setText("Transcript ready. Review it, then press Send to share it with Yuki.")
            self.chat_status.setText("Transcript was produced locally; nothing was sent yet.")

        def _send(self):
            if self.controller is None or self.busy:
                return
            prompt = self.message.text().strip()
            if not prompt:
                return
            self.busy = True
            self.message.clear()
            self.send_button.setEnabled(False)
            self.message.setEnabled(False)
            self.voice_button.setEnabled(False)
            self.memory_toggle.setEnabled(False)
            self.plan_propose_button.setEnabled(False)
            self.transcript.appendPlainText("You: " + prompt)
            self.chat_status.setText("Yuki is thinking…")
            worker = ChatWorker(self.controller, prompt)
            worker.signals.finished.connect(self._chat_finished)
            self.pool.start(worker)

        @Slot(str, object)
        def _chat_finished(self, reply: str, error: Any):
            self.busy = False
            self.send_button.setEnabled(True)
            self.message.setEnabled(True)
            self.voice_button.setEnabled(
                self.voice_session is not None and self.voice_session.enabled
            )
            self.memory_toggle.setEnabled(True)
            self.plan_propose_button.setEnabled(True)
            if error is not None:
                self.chat_status.setText("Request failed (" + type(error).__name__ + ").")
                if isinstance(error, PermissionError):
                    self._return_to_login()
            else:
                self.transcript.appendPlainText("Yuki: " + reply)
                self.chat_status.setText("Ready")
                self._start_spoken_reply(reply)

        def _clear_authenticated_session_ui(self):
            if self.voice_session is not None:
                _close_voice_session(self.voice_session, self.voice_status)
            self.voice_session = None
            if self.speech_session is not None:
                try:
                    self.speech_session.close()
                except Exception as exc:
                    # Continue clearing authenticated UI even if the audio
                    # backend reports an interruption failure.
                    self.chat_status.setText(
                        "Warning: speech backend cleanup failed (" + type(exc).__name__ + ")."
                    )
            self.speech_session = None
            self.speech_worker = None
            self.spoken_replies_checkbox.blockSignals(True)
            self.spoken_replies_checkbox.setChecked(False)
            self.spoken_replies_checkbox.blockSignals(False)
            self.spoken_replies_checkbox.setEnabled(False)
            self.speech_stop_button.setEnabled(False)
            self.voice_checkbox.blockSignals(True)
            self.voice_checkbox.setChecked(False)
            self.voice_checkbox.blockSignals(False)
            self.voice_button.setEnabled(False)
            self.voice_stop_button.setEnabled(False)
            self.voice_status.setText("Microphone off. No background listening.")
            self.memory_toggle.blockSignals(True)
            self.memory_toggle.setChecked(False)
            self.memory_toggle.blockSignals(False)
            self.local_learning_toggle.blockSignals(True)
            self.model_training_toggle.blockSignals(True)
            self.local_learning_toggle.setChecked(False)
            self.model_training_toggle.setChecked(False)
            self.model_training_toggle.setEnabled(False)
            self.local_learning_toggle.blockSignals(False)
            self.model_training_toggle.blockSignals(False)
            self.learning_status.setText("Sign in to manage learning consent.")
            self.transcript.clear()
            self.specialist_list.clear()
            self.installed_skill_list.clear()
            self.installed_skill_details.clear()
            self.skill_status.setText("Sign in to inspect installed desktop skills.")
            self.task_list.clear()
            self.task_progress_view.clear()
            self.backup_path.clear()
            self.backup_passphrase.clear()
            self.backup_confirmation.clear()
            self.restore_path.clear()
            self.restore_destination.clear()
            self.restore_passphrase.clear()
            self.migration_source.clear()
            self.migration_destination.clear()
            self._clear_migration_preview()
            self.migration_source_button.setEnabled(True)
            self.migration_destination_button.setEnabled(True)
            self.migration_status.setText("Sign in to use migration.")
            self.backup_status.setText("Sign in to use backup and restore.")
            self.task_approve_button.setEnabled(False)
            self.task_cancel_button.setEnabled(False)
            self.current_plan = None
            self.plan_goal.clear()
            self.plan_details.clear()
            self.plan_dispatch_button.setEnabled(False)
            self.plan_cancel_button.setEnabled(False)


        def _return_to_login(self):
            if hasattr(self, "skill_preview_state"):
                self._clear_remote_skill_preview()
            controller = self.controller
            cleanup_error = _close_expired_controller(controller)
            self._clear_authenticated_session_ui()
            if cleanup_error is not None:
                # Keep the closed controller reachable so cleanup can be retried.
                # Only the sign-out action remains enabled; the bridge rejects all
                # chat and specialist operations while its authorization gate is shut.
                self.pages.setCurrentIndex(1)
                self._restrict_to_logout_retry()
                self.chat_status.setText(
                    "Session expired; cleanup is incomplete. Retry sign out before signing in again."
                )
                self.login_status.setText(
                    "Local session cleanup is incomplete ("
                    + type(cleanup_error).__name__ + "). Retry sign out."
                )
                return
            self.controller = None
            self.pages.setCurrentIndex(0)

        def _restrict_to_logout_retry(self):
            self.setEnabled(True)
            _restrict_session_to_logout_retry(
                self.authenticated_tabs,
                (
                    self.memory_toggle, self.transcript, self.message, self.send_button,
                    self.voice_checkbox, self.voice_button, self.voice_stop_button,
                    self.voice_status,
                ),
                self.logout_button,
                self.chat_status,
            )

        @Slot(object)
        def _logout_finished(self, error: Any):
            self._logout_started = False
            self._logout_worker = None
            if error is not None:
                # Keep the closed bridge attached so a second sign-out attempt
                # can retry any cleanup step that failed. Returning to login and
                # discarding it here would make the retry path unreachable.
                self._clear_authenticated_session_ui()
                self.logout_button.setText("Retry sign out")
                self.chat_status.setText(
                    "Sign-out cleanup incomplete. Other session actions are blocked; retry sign out."
                )
                if not self._shutdown_started:
                    self._restrict_to_logout_retry()
                QMessageBox.warning(
                    self, "Sign out",
                    "Session cleanup did not fully complete (" + type(error).__name__ + "). "
                    "Yuki has closed the session action gate. Retry sign out to finish cleanup."
                )
                return
            self.controller = None
            self._return_to_login()
            if not self._shutdown_started:
                self.setEnabled(True)
            self.logout_button.setText("Sign out")
            self.login_status.setText("You are signed out.")

        def _logout(self):
            if self._logout_started or self._shutdown_started:
                return
            self._logout_started = True
            if self.voice_session is not None:
                _close_voice_session(self.voice_session, self.voice_status)
            if self.speech_session is not None:
                session = self.speech_session
                self.speech_session = None
                # The single-thread worker pool drains active playback before
                # LogoutWorker runs. Detach/revoke now; the worker completion
                # callback closes the backend after speak_stream() has returned.
                _retire_speech_session(
                    session, playback_active=self.speech_worker is not None,
                    status_label=self.chat_status,
                )
            self.setEnabled(False)
            self.login_status.setText(
                "Yuki is finishing active work before signing out…"
            )
            worker = LogoutWorker(self.controller, self.sessions)
            worker.signals.finished.connect(self._logout_finished)
            self._logout_worker = worker
            # The single-thread pool guarantees this runs after the active
            # request, so logout cannot close its runtime underneath inference.
            self.pool.start(worker)

        @Slot(object)
        def _shutdown_finished(self, error: Any):
            if error is not None:
                # Keep the controller and lifecycle attached. Their failed
                # cleanup hooks are retryable; do not exit with revocation
                # incomplete or silently discard the only retry handle.
                self._shutdown_started = False
                self.setEnabled(True)
                self.login_status.setText(
                    "Shutdown cleanup incomplete. Session actions remain blocked. "
                    "Close Yuki again to retry cleanup."
                )
                QMessageBox.warning(
                    self, "Yuki shutdown",
                    "Yuki could not complete every cleanup operation ("
                    + type(error).__name__
                    + "). Successful steps were retained; close Yuki again to retry failed cleanup."
                )
                return
            self._shutdown_complete = True
            self.controller = None
            self.close()

        def closeEvent(self, event):
            if self._shutdown_complete:
                event.accept()
                return
            event.ignore()
            if self._shutdown_started:
                return
            self._shutdown_started = True
            if self.lifecycle is None and self._startup_cleanup_failures:
                remaining = _close_startup_resources(
                    self._startup_cleanup_failures,
                )
                self._startup_cleanup_failures = remaining
                if remaining:
                    self._shutdown_started = False
                    self.setEnabled(True)
                    self.login_status.setText(
                        "Startup cleanup remains incomplete. Close Yuki again to retry."
                    )
                    return
            if self.voice_session is not None:
                _close_voice_session(self.voice_session, self.voice_status)
            if self.speech_session is not None:
                session = self.speech_session
                self.speech_session = None
                # Revoke immediately; defer backend close until the active
                # single-thread-pool speech worker has finished playback.
                _retire_speech_session(
                    session, playback_active=self.speech_worker is not None,
                    status_label=self.chat_status,
                )
            self.setEnabled(False)
            self.login_status.setText(
                "Yuki is safely signing out and shutting down…"
            )
            # The pool is single-threaded: this shutdown task runs only after
            # any active provider/backup/plan operation has returned. Resource
            # closure therefore cannot race an in-flight desktop operation.
            worker = ShutdownWorker(self.lifecycle, self.controller, self.sessions)
            worker.signals.finished.connect(self._shutdown_finished)
            self._shutdown_worker = worker
            self.pool.start(worker)

    app = QApplication.instance() or QApplication(sys.argv)
    window = YukiWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run())
