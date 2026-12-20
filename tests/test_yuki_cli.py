import json
import os
import unittest
from contextlib import closing
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

from yuki_cli import build_parser, run_cli
from companion.memory import MemoryConsentStore
import tempfile
from pathlib import Path
from automation.agent_coordinator import AgentPlan, PlannedSubtask
from automation.task_runtime import TaskSummary


class FakeProvider:
    def __init__(self, available=True, answer="hello"):
        self.available = available
        self.answer = answer
        self.prompts = []
        self.closed = False

    def close(self):
        self.closed = True

    def is_available(self):
        return self.available

    def generate(self, prompt):
        self.prompts.append(prompt)
        return self.answer


class FakeReport:
    def to_dict(self):
        return {"operating_system": "TestOS", "capabilities": {}}


class YukiCliTests(unittest.TestCase):
    def test_skills_audit_is_static_and_does_not_initialize_provider(self):
        report = {
            "skill_module_count": 2,
            "registry_import_count": 1,
            "directly_wired": ["time_skill"],
            "not_directly_wired": ["sample_skill"],
            "issues": [],
            "interpretation": "Static imports are only a wiring signal.",
        }
        output = []
        with patch("core.skill_registry_audit.audit_skill_registry", return_value=report) as audit:
            code = run_cli(
                ["skills", "audit"],
                config_loader=lambda: (_ for _ in ()).throw(
                    AssertionError("skill audit must not load provider configuration")
                ),
                provider_factory=lambda config: (_ for _ in ()).throw(
                    AssertionError("skill audit must not initialize a provider")
                ),
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        audit.assert_called_once()
        self.assertEqual(json.loads(output[0]), report)

    def test_external_skill_inventory_resolves_relative_workspace_through_portable_root(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace"
            output = []
            with patch("yuki_cli.workspace_path", return_value=workspace) as resolve, patch(
                "core.installed_skill_registry.list_installed_skills", return_value=(),
            ):
                code = run_cli(
                    ["skills", "external", "installed-list"],
                    config_loader=lambda: {"workspace": "./yuki_workspace"},
                    output_fn=output.append,
                )
            self.assertEqual(code, 0)
            resolve.assert_called_once_with("./yuki_workspace")
            self.assertEqual(json.loads(output[0])["count"], 0)

    def test_skills_audit_command_is_exposed_in_cli_parser(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        skill_choices = choices["skills"]._subparsers._group_actions[0].choices
        self.assertIn("audit", skill_choices)

    def test_doctor_includes_provider_setup_without_live_request(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: {"provider": "openai", "openai_model": "gpt-4.1-mini"},
            readiness_builder=lambda: FakeReport(),
            provider_readiness_builder=lambda _config: {
                "provider": "openai", "status": "needs_setup", "verified": False,
                "detail": "Set OPENAI_API_KEY and select an OpenAI model.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertEqual(report["provider"]["provider"], "openai")
        self.assertEqual(report["provider"]["status"], "needs_setup")
        self.assertFalse(report["provider"]["verified"])

    def test_doctor_strict_fails_when_provider_needs_setup(self):
        output = []
        code = run_cli(
            ["doctor", "--strict"],
            config_loader=lambda: {"provider": "openai"},
            readiness_builder=lambda: FakeReport(),
            provider_readiness_builder=lambda _config: {
                "provider": "openai", "status": "needs_setup", "verified": False,
                "detail": "Provider credentials are missing.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        report = json.loads(output[0])
        self.assertEqual(report["readiness_gate"]["mode"], "strict")
        self.assertFalse(report["readiness_gate"]["passed"])
        self.assertEqual(report["readiness_gate"]["blocking_reasons"], ["provider_setup_required"])

    def test_doctor_informational_mode_does_not_fail_for_missing_provider_setup(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: {"provider": "openai"},
            readiness_builder=lambda: FakeReport(),
            provider_readiness_builder=lambda _config: {
                "provider": "openai", "status": "needs_setup", "verified": False,
                "detail": "Provider credentials are missing.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(output[0])["readiness_gate"]["passed"])

    def test_doctor_returns_nonzero_for_invalid_provider_configuration(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: {"provider": "unsupported"},
            readiness_builder=lambda: FakeReport(),
            provider_readiness_builder=lambda _config: {
                "provider": "unsupported", "status": "invalid_configuration",
                "verified": False, "detail": "The selected provider is not supported.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output[0])["provider"]["status"], "invalid_configuration")

    def test_doctor_reports_configuration_error_without_exposing_details(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: (_ for _ in ()).throw(RuntimeError("private config details")),
            readiness_builder=lambda: FakeReport(),
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output[0])["provider"]["status"], "configuration_error")
        self.assertNotIn("private config details", output[0])


    def test_specialist_catalog_list_is_read_only_and_does_not_initialize_provider(self):
        profiles = (
            SimpleNamespace(
                agent_id="yuki_market_research",
                name="Yuki Market Research Specialist",
                capability="market_research",
                family="research",
                focus="Market sizing and demand signals.",
            ),
        )
        output = []
        with patch("automation.specialist_catalog.specialist_catalog", return_value=profiles):
            code = run_cli(
                ["agents", "catalog", "list"],
                config_loader=lambda: (_ for _ in ()).throw(
                    AssertionError("catalog inspection must not load provider configuration")
                ),
                provider_factory=lambda config: (_ for _ in ()).throw(
                    AssertionError("catalog inspection must not initialize a provider")
                ),
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output[0]), [{
            "agent_id": "yuki_market_research",
            "name": "Yuki Market Research Specialist",
            "capability": "market_research",
            "family": "research",
            "focus": "Market sizing and demand signals.",
        }])

    def test_specialist_catalog_command_is_exposed_in_cli_parser(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        self.assertIn("agents", choices)
        agent_choices = choices["agents"]._subparsers._group_actions[0].choices
        self.assertIn("catalog", agent_choices)
        catalog_choices = agent_choices["catalog"]._subparsers._group_actions[0].choices
        self.assertIn("list", catalog_choices)


    def test_skills_scan_is_static_and_does_not_initialize_provider(self):
        candidate = SimpleNamespace(
            module="sample_skill",
            class_names=("SampleSkill",),
            declared_names=("declared-name",),
            has_execute_method=True,
        )
        report = SimpleNamespace(
            candidates=(candidate,),
            skipped=({"module": "helper", "reason": "no statically identifiable Skill subclass"},),
            failed=(),
        )
        output = []
        with patch("skills.skill_catalog.discover_skill_candidates", return_value=report) as discover:
            code = run_cli(
                ["skills", "scan"],
                config_loader=lambda: (_ for _ in ()).throw(
                    AssertionError("static skill scan must not load provider configuration")
                ),
                provider_factory=lambda config: (_ for _ in ()).throw(
                    AssertionError("static skill scan must not initialize a provider")
                ),
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        discover.assert_called_once()
        payload = json.loads(output[0])
        self.assertEqual(payload["discovery_mode"], "static_ast_no_import")
        self.assertEqual(payload["candidates"][0]["module"], "sample_skill")
        self.assertNotIn("path", payload["candidates"][0])
        self.assertEqual(payload["skipped"][0]["module"], "helper")

    def test_skills_manifests_is_metadata_only_and_does_not_initialize_provider(self):
        candidate = SimpleNamespace(
            name="weather",
            description="Weather lookup",
            risk="low",
            permissions=("network",),
            manifest_path="weather.skill.json",
            entrypoint="weather.py",
            content_sha256="a" * 64,
        )
        output = []
        with patch("skills.metadata_discovery.discover_skill_manifests", return_value=(candidate,)) as discover:
            code = run_cli(
                ["skills", "manifests"],
                config_loader=lambda: (_ for _ in ()).throw(
                    AssertionError("manifest discovery must not load provider configuration")
                ),
                provider_factory=lambda config: (_ for _ in ()).throw(
                    AssertionError("manifest discovery must not initialize a provider")
                ),
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        discover.assert_called_once()
        payload = json.loads(output[0])
        self.assertEqual(payload["discovery_mode"], "json_manifest_metadata_only")
        self.assertFalse(payload["execution_enabled"])
        self.assertEqual(payload["candidates"][0]["status"], "pending_review")
        self.assertEqual(payload["candidates"][0]["manifest_sha256"], "a" * 64)

    def test_skills_manifests_command_is_exposed_in_cli_parser(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        skill_choices = choices["skills"]._subparsers._group_actions[0].choices
        self.assertIn("manifests", skill_choices)

    def test_skill_approval_commands_are_exposed_in_cli_parser(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        skill_choices = choices["skills"]._subparsers._group_actions[0].choices
        self.assertIn("approvals", skill_choices)
        self.assertIn("approve", skill_choices)
        self.assertIn("revoke", skill_choices)

    def test_skill_approval_audit_classifies_current_stale_missing_and_revoked(self):
        current = SimpleNamespace(name="weather", content_sha256="a" * 64)
        records = (
            {"name": "weather", "manifest_sha256": "a" * 64, "revoked": False},
            {"name": "weather", "manifest_sha256": "b" * 64, "revoked": False},
            {"name": "removed", "manifest_sha256": "c" * 64, "revoked": False},
            {"name": "weather", "manifest_sha256": "d" * 64, "revoked": True},
        )
        store = Mock()
        store.list_approvals.return_value = records
        output = []
        with tempfile.TemporaryDirectory() as workspace, \
             patch("core.approved_skill_wiring.SkillApprovalStore", return_value=store), \
             patch("skills.metadata_discovery.discover_skill_manifests", return_value=(current,)):
            code = run_cli(
                ["skills", "approvals", "audit"],
                config_loader=lambda: {"workspace": workspace},
                provider_factory=lambda _config: (_ for _ in ()).throw(
                    AssertionError("approval audit must not initialize a provider")
                ),
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertFalse(report["execution_enabled"])
        self.assertEqual(
            [item["status"] for item in report["approvals"]],
            [
                "approved_current_manifest",
                "stale_manifest_digest",
                "manifest_not_found",
                "revoked",
            ],
        )

    def test_skill_approval_requires_confirmation_and_records_exact_manifest_digest(self):
        candidate = SimpleNamespace(
            name="weather",
            manifest_path="weather.skill.json",
            content_sha256="b" * 64,
        )
        store = Mock()
        output = []
        with tempfile.TemporaryDirectory() as workspace, \
             patch("skills.metadata_discovery.discover_skill_manifests", return_value=(candidate,)), \
             patch("core.approved_skill_wiring.SkillApprovalStore", return_value=store), \
             patch("core.local_owner_identity.load_or_create_local_owner_id", return_value="local-test-owner"):
            code = run_cli(
                ["skills", "approve", "weather"],
                config_loader=lambda: {"workspace": workspace},
                input_fn=lambda _prompt: "yes",
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        store.approve.assert_called_once_with(candidate, approved_by="local-test-owner")
        payload = json.loads(output[-1])
        self.assertEqual(payload["manifest_sha256"], "b" * 64)
        self.assertFalse(payload["execution_enabled"])
        self.assertEqual(payload["status"], "approved_manifest_only")

    def test_skill_approval_decline_does_not_write_approval(self):
        candidate = SimpleNamespace(
            name="weather",
            manifest_path="weather.skill.json",
            content_sha256="c" * 64,
        )
        store = Mock()
        output = []
        with tempfile.TemporaryDirectory() as workspace, \
             patch("skills.metadata_discovery.discover_skill_manifests", return_value=(candidate,)), \
             patch("core.approved_skill_wiring.SkillApprovalStore", return_value=store):
            code = run_cli(
                ["skills", "approve", "weather"],
                config_loader=lambda: {"workspace": workspace},
                input_fn=lambda _prompt: "no",
                output_fn=output.append,
            )
        self.assertEqual(code, 2)
        store.approve.assert_not_called()
        self.assertIn("cancelled", output[-1].lower())

    def test_skill_revoke_targets_exact_digest_without_provider_startup(self):
        store = Mock()
        store.revoke.return_value = True
        output = []
        with tempfile.TemporaryDirectory() as workspace, \
             patch("core.approved_skill_wiring.SkillApprovalStore", return_value=store):
            code = run_cli(
                ["skills", "revoke", "weather", "--sha256", "d" * 64],
                config_loader=lambda: {"workspace": workspace},
                provider_factory=lambda _config: (_ for _ in ()).throw(
                    AssertionError("skill approval operations must not initialize providers")
                ),
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        store.revoke.assert_called_once_with("weather", "d" * 64)
        self.assertTrue(json.loads(output[0])["revoked"])

    def test_skill_approvals_list_returns_persistent_inventory(self):
        store = Mock()
        store.list_approvals.return_value = ({"name": "weather", "revoked": False},)
        output = []
        with tempfile.TemporaryDirectory() as workspace, \
             patch("core.approved_skill_wiring.SkillApprovalStore", return_value=store):
            code = run_cli(
                ["skills", "approvals", "list"],
                config_loader=lambda: {"workspace": workspace},
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output[0]), [{"name": "weather", "revoked": False}])

    def test_skills_scan_command_is_exposed_in_cli_parser(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        self.assertIn("skills", choices)
        skill_choices = choices["skills"]._subparsers._group_actions[0].choices
        self.assertIn("scan", skill_choices)


    def test_brain_tasks_list_returns_only_authorized_redacted_summaries(self):
        summary = TaskSummary(
            task_id="task-123",
            name="Market research",
            state="pending_approval",
            version=1,
            attempts=0,
            created_at="2026-12-13T00:00:00+00:00",
            updated_at="2026-12-13T00:00:00+00:00",
            lease_owner=None,
            lease_expires_at=None,
        )
        task_runtime = SimpleNamespace(
            list_task_summaries=Mock(return_value=[summary]),
        )
        workers = SimpleNamespace(
            runtime=task_runtime,
            operator_actor_id="local-operator",
        )
        runtime = SimpleNamespace(
            brain=Mock(),
            workers=workers,
            close=Mock(),
        )
        output = []
        code = run_cli(
            ["brain", "tasks", "list", "--state", "pending_approval", "--limit", "5"],
            config_loader=lambda: {"workspace": "/tmp/yuki-task-list"},
            application_runtime_factory=lambda config: runtime,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        task_runtime.list_task_summaries.assert_called_once_with(
            actor_id="local-operator",
            state="pending_approval",
            limit=5,
        )
        payload = json.loads(output[0])
        self.assertEqual(payload[0]["task_id"], "task-123")
        self.assertNotIn("result", payload[0])
        self.assertNotIn("steps", payload[0])
        runtime.close.assert_called_once_with()

    def test_brain_task_approval_requires_confirmation_and_binds_version_and_session(self):
        task_runtime = SimpleNamespace(
            approve=Mock(return_value=SimpleNamespace(
                task_id="task-123", state="queued", version=2,
            )),
        )
        supervisor = SimpleNamespace(run_cycle=Mock())
        workers = SimpleNamespace(
            runtime=task_runtime,
            operator_actor_id="local-operator",
            approval_session_id="fresh-approval-session",
            supervisor=supervisor,
        )
        runtime = SimpleNamespace(brain=Mock(), workers=workers, close=Mock())
        output = []
        code = run_cli(
            ["brain", "tasks", "approve", "task-123", "--version", "1"],
            config_loader=lambda: {"workspace": "/tmp/yuki-task-approval"},
            application_runtime_factory=lambda config: runtime,
            input_fn=lambda prompt: "yes",
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        task_runtime.approve.assert_called_once_with(
            actor_id="local-operator",
            task_id="task-123",
            session_id="fresh-approval-session",
            expected_version=1,
        )
        self.assertEqual(json.loads(output[0])["approval"], "recorded")
        runtime.close.assert_called_once_with()

    def test_brain_task_approval_cancelled_without_operator_confirmation(self):
        task_runtime = SimpleNamespace(approve=Mock())
        workers = SimpleNamespace(
            runtime=task_runtime,
            operator_actor_id="local-operator",
            approval_session_id="fresh-session",
            supervisor=SimpleNamespace(run_cycle=Mock()),
        )
        runtime = SimpleNamespace(brain=Mock(), workers=workers, close=Mock())
        output = []
        code = run_cli(
            ["brain", "tasks", "approve", "task-123", "--version", "1"],
            config_loader=lambda: {"workspace": "/tmp/yuki-task-approval"},
            application_runtime_factory=lambda config: runtime,
            input_fn=lambda prompt: "no",
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        task_runtime.approve.assert_not_called()
        self.assertIn("cancelled", output[0].lower())
        runtime.close.assert_called_once_with()

    def test_brain_run_cycle_requires_confirmation_and_reports_bounded_result(self):
        report = SimpleNamespace(
            recovered_task_ids=("task-expired",),
            processed_count=2,
            succeeded_count=1,
            failed_count=1,
            idle=True,
        )
        supervisor = SimpleNamespace(
            run_cycle=Mock(return_value=report),
            max_tasks_per_cycle=3,
            max_workers=2,
        )
        workers = SimpleNamespace(
            runtime=SimpleNamespace(),
            operator_actor_id="local-operator",
            approval_session_id="fresh-session",
            supervisor=supervisor,
        )
        runtime = SimpleNamespace(brain=Mock(), workers=workers, close=Mock())
        output = []
        code = run_cli(
            ["brain", "tasks", "run-cycle"],
            config_loader=lambda: {"workspace": "/tmp/yuki-task-cycle"},
            application_runtime_factory=lambda config: runtime,
            input_fn=lambda prompt: "yes",
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        supervisor.run_cycle.assert_called_once_with()
        payload = json.loads(output[0])
        self.assertEqual(payload["processed_count"], 2)
        self.assertEqual(payload["max_tasks_per_cycle"], 3)
        self.assertEqual(payload["max_workers"], 2)
        runtime.close.assert_called_once_with()

    def test_brain_task_operator_commands_are_exposed_in_cli_parser(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        task_choices = choices["brain"]._subparsers._group_actions[0].choices["tasks"]._subparsers._group_actions[0].choices
        self.assertIn("approve", task_choices)
        self.assertIn("run-cycle", task_choices)

    def test_brain_tasks_list_is_exposed_in_cli_parser(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        brain_choices = choices["brain"]._subparsers._group_actions[0].choices
        self.assertIn("tasks", brain_choices)
        task_choices = brain_choices["tasks"]._subparsers._group_actions[0].choices
        self.assertIn("list", task_choices)


    def test_chat_memory_context_requires_explicit_consent_and_can_be_disabled(self):
        class Conversations:
            def list(self, *, owner_id, limit):
                return []

            def create(self, *, owner_id):
                return {"conversation_id": "memory-consent-chat", "version": 0}

        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            runtime = SimpleNamespace(
                owner_id="local-memory-owner",
                conversations=Conversations(),
                memory_consent_store=consent,
                close=Mock(),
            )
            inputs = iter([
                "/memory context status",
                "/memory context enable",
                "yes",
                "/memory context status",
                "/memory context disable",
                "/quit",
            ])
            output = []
            code = run_cli(
                ["chat"],
                config_loader=lambda: {"workspace": directory},
                application_runtime_factory=lambda config: runtime,
                input_fn=lambda prompt: next(inputs),
                output_fn=output.append,
            )
            self.assertEqual(code, 0)
            self.assertTrue(any("context is disabled" in line for line in output))
            self.assertIn("Yuki: Saved memory context enabled.", output)
            self.assertIn("Yuki: Saved memory context disabled. Existing notes were not deleted.", output)
            self.assertFalse(consent.is_enabled("local-memory-owner"))
            runtime.close.assert_called_once_with()

    def test_chat_memory_context_enable_is_denied_without_confirmation(self):
        class Conversations:
            def list(self, *, owner_id, limit):
                return []

            def create(self, *, owner_id):
                return {"conversation_id": "memory-consent-denied", "version": 0}

        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            runtime = SimpleNamespace(
                owner_id="local-memory-owner",
                conversations=Conversations(),
                memory_consent_store=consent,
                close=Mock(),
            )
            inputs = iter(["/memory context enable", "no", "/quit"])
            output = []
            code = run_cli(
                ["chat"],
                config_loader=lambda: {"workspace": directory},
                application_runtime_factory=lambda config: runtime,
                input_fn=lambda prompt: next(inputs),
                output_fn=output.append,
            )
            self.assertEqual(code, 0)
            self.assertIn("Yuki: Memory context remains disabled.", output)
            self.assertFalse(consent.is_enabled("local-memory-owner"))

    def test_default_brain_command_uses_shared_application_runtime(self):
        brain = Mock()
        brain.create_plan.return_value = AgentPlan(
            "plan-shared", "request-shared", "2026-12-12T00:00:00Z", (),
        )
        runtime = SimpleNamespace(brain=brain, close=Mock())
        app_factory = Mock(return_value=runtime)
        output = []
        code = run_cli(
            ["brain", "plan", "Research the market"],
            config_loader=lambda: {"workspace": "/tmp/yuki-shared"},
            application_runtime_factory=app_factory,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        app_factory.assert_called_once_with({"workspace": "/tmp/yuki-shared"})
        brain.create_plan.assert_called_once()
        runtime.close.assert_called_once_with()

    def test_default_chat_command_uses_shared_application_runtime(self):
        class Conversations:
            def list(self, *, owner_id, limit):
                return []

            def create(self, *, owner_id):
                return {"conversation_id": "shared-chat", "version": 0}

        runtime = SimpleNamespace(
            owner_id="local-shared-owner",
            conversations=Conversations(),
            close=Mock(),
        )
        app_factory = Mock(return_value=runtime)
        inputs = iter(["/quit"])
        output = []
        code = run_cli(
            ["chat"],
            config_loader=lambda: {"workspace": "/tmp/yuki-shared"},
            application_runtime_factory=app_factory,
            input_fn=lambda prompt: next(inputs),
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        app_factory.assert_called_once_with({"workspace": "/tmp/yuki-shared"})
        runtime.close.assert_called_once_with()

    def test_brain_plan_uses_local_brain_runtime_and_closes_it(self):
        plan = AgentPlan(
            plan_id="plan-123",
            idempotency_key="brain:request-1",
            created_at="2026-12-12T00:00:00+00:00",
            subtasks=(
                PlannedSubtask(
                    subtask_id="research", agent_id="yuki_market_research",
                    description="Research the market", required_capabilities=("market_research",),
                    required_permissions=(), depends_on=(), requires_approval=True,
                    task_id="task-123", status="pending_approval",
                ),
            ),
        )
        brain = Mock()
        brain.create_plan.return_value = plan
        runtime = SimpleNamespace(brain=brain, close=Mock())
        output = []
        code = run_cli(
            ["brain", "plan", "Research the market", "--request-id", "request-1"],
            config_loader=lambda: {"workspace": "/tmp/yuki-brain-test"},
            brain_runtime_factory=lambda config: runtime,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        brain.create_plan.assert_called_once_with(
            "Research the market", idempotency_key="request-1",
        )
        self.assertEqual(json.loads(output[0])["plan_id"], "plan-123")
        runtime.close.assert_called_once_with()

    def test_brain_status_uses_durable_plan_id(self):
        plan = AgentPlan("plan-456", "brain:key", "2026-12-12T00:00:00Z", ())
        brain = Mock()
        brain.get_plan.return_value = plan
        runtime = SimpleNamespace(brain=brain, close=Mock())
        output = []
        code = run_cli(
            ["brain", "status", "plan-456"],
            config_loader=lambda: {},
            brain_runtime_factory=lambda config: runtime,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        brain.get_plan.assert_called_once_with("plan-456")
        self.assertEqual(json.loads(output[0])["plan_id"], "plan-456")
        runtime.close.assert_called_once_with()

    def test_brain_command_failure_is_sanitized_and_runtime_is_closed(self):
        runtime = SimpleNamespace(
            brain=SimpleNamespace(create_plan=Mock(side_effect=RuntimeError("secret data"))),
            close=Mock(),
        )
        output = []
        code = run_cli(
            ["brain", "plan", "Research"],
            config_loader=lambda: {},
            brain_runtime_factory=lambda config: runtime,
            output_fn=output.append,
        )
        self.assertEqual(code, 4)
        self.assertEqual(output, ["Yuki Brain request failed (RuntimeError)."])
        self.assertNotIn("secret data", output[0])
        runtime.close.assert_called_once_with()

    def test_brain_subcommands_are_exposed_in_cli_parser(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        self.assertIn("brain", choices)
        self.assertIn("plan", choices["brain"]._subparsers._group_actions[0].choices)
        self.assertIn("status", choices["brain"]._subparsers._group_actions[0].choices)

    def test_capabilities_list_is_read_only_and_does_not_initialize_provider(self):
        expected = [{"capability_id": "chat", "status": "implemented"}]
        output = []
        with patch("core.capabilities.capability_readiness", return_value=expected) as inventory:
            code = run_cli(
                ["capabilities", "list"],
                config_loader=lambda: (_ for _ in ()).throw(
                    AssertionError("capability inventory must not load provider configuration")
                ),
                provider_factory=lambda config: (_ for _ in ()).throw(
                    AssertionError("capability inventory must not initialize a provider")
                ),
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output[0]), expected)
        inventory.assert_called_once()
        self.assertIn("repository_root", inventory.call_args.kwargs)

    def test_capabilities_list_is_exposed_in_cli_parser(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        self.assertIn("capabilities", choices)
        self.assertIn("list", choices["capabilities"]._subparsers._group_actions[0].choices)

    def test_web_command_dispatches_without_provider_initialization(self):
        launcher = Mock(return_value=0)
        with patch.dict(sys.modules, {"api.launcher": SimpleNamespace(main=launcher)}):
            code = run_cli(
                ["web"],
                config_loader=lambda: (_ for _ in ()).throw(
                    AssertionError("web startup owns its API composition")
                ),
                provider_factory=lambda config: (_ for _ in ()).throw(
                    AssertionError("web command must not create CLI provider")
                ),
            )
        self.assertEqual(code, 0)
        launcher.assert_called_once_with()

    def test_desktop_command_dispatches_without_provider_initialization(self):
        launcher = Mock(return_value=0)
        with patch.dict(sys.modules, {"ui.desktop.launch": SimpleNamespace(run=launcher)}):
            code = run_cli(
                ["desktop"],
                config_loader=lambda: (_ for _ in ()).throw(
                    AssertionError("desktop startup owns its composition")
                ),
                provider_factory=lambda config: (_ for _ in ()).throw(
                    AssertionError("desktop command must not create CLI provider")
                ),
            )
        self.assertEqual(code, 0)
        launcher.assert_called_once_with()

    def test_web_and_desktop_are_visible_in_cli_help(self):
        parser = build_parser()
        self.assertIn("web", parser._subparsers._group_actions[0].choices)
        self.assertIn("desktop", parser._subparsers._group_actions[0].choices)

    def test_chat_uses_persistent_runtime_and_closes_it(self):
        class Conversations:
            def __init__(self):
                self.items = []
                self.history_calls = 0
                self.reply_calls = 0

            def list(self, *, owner_id, limit):
                return list(self.items[:limit])

            def create(self, *, owner_id, title="New conversation"):
                item = {"conversation_id": "conversation-1234567890", "title": title, "version": 0}
                self.items.insert(0, item)
                return item

            def history(self, *, owner_id, conversation_id, limit=100):
                self.history_calls += 1
                return [{"role": "user", "content": "hello"}]

            def reply(self, **kwargs):
                self.reply_calls += 1
                return {"answer": "saved answer", "version": 2, "status": "completed"}

        class Runtime:
            def __init__(self):
                self.owner_id = "local-test-owner"
                self.conversations = Conversations()
                self.closed = False

            def close(self):
                self.closed = True

        runtime = Runtime()
        output = []
        inputs = iter(["hello", "/history", "/quit"])
        code = run_cli(
            ["chat"],
            config_loader=lambda: {},
            conversation_runtime_factory=lambda config: runtime,
            input_fn=lambda prompt: next(inputs),
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertTrue(runtime.closed)
        self.assertEqual(runtime.conversations.reply_calls, 1)
        self.assertEqual(runtime.conversations.history_calls, 1)
        self.assertIn("Yuki> saved answer", output)

    def test_chat_recovers_control_after_generation_keyboard_interrupt(self):
        class Conversations:
            def __init__(self):
                self.items = []
                self.reply_calls = 0

            def list(self, *, owner_id, limit):
                return list(self.items[:limit])

            def create(self, *, owner_id, title="New conversation"):
                item = {"conversation_id": "conversation-interrupt-12345",
                        "title": title, "version": 0}
                self.items.insert(0, item)
                return item

            def reply(self, **kwargs):
                self.reply_calls += 1
                raise KeyboardInterrupt()

        class Runtime:
            owner_id = "local-test-owner"

            def __init__(self):
                self.conversations = Conversations()
                self.closed = False

            def close(self):
                self.closed = True

        runtime = Runtime()
        output = []
        inputs = iter(["hello", "/quit"])
        code = run_cli(
            ["chat"],
            config_loader=lambda: {},
            conversation_runtime_factory=lambda config: runtime,
            input_fn=lambda prompt: next(inputs),
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertTrue(runtime.closed)
        self.assertEqual(runtime.conversations.reply_calls, 1)
        self.assertTrue(any("Generation interrupted" in line for line in output))

    def test_ask_uses_configured_provider_and_returns_answer(self):
        provider = FakeProvider(answer="real answer")
        output = []
        code = run_cli(
            ["ask", "hello"],
            config_loader=lambda: {"provider": "fake"},
            provider_factory=lambda config: provider,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertEqual(output, ["real answer"])
        self.assertEqual(provider.prompts, ["hello"])
        self.assertTrue(provider.closed)

    def test_provider_test_sends_explicit_fixed_probe_and_hides_response(self):
        provider = FakeProvider(answer="YUKI_CONNECTION_OK")
        output = []
        code = run_cli(
            ["provider-test"],
            config_loader=lambda: {},
            provider_factory=lambda config: provider,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertEqual(provider.prompts, ["Reply with exactly: YUKI_CONNECTION_OK"])
        report = json.loads(output[0])
        self.assertEqual(report["status"], "connection_verified")
        self.assertTrue(report["verified"])
        self.assertNotIn("YUKI_CONNECTION_OK", output[0])
        self.assertTrue(provider.closed)

    def test_provider_test_does_not_claim_offline_mode_is_model_inference(self):
        from providers.offline import OfflineProvider

        output = []
        code = run_cli(
            ["provider-test"],
            config_loader=lambda: {},
            provider_factory=lambda _config: OfflineProvider(),
            output_fn=output.append,
        )
        report = json.loads(output[0])
        self.assertEqual(code, 0)
        self.assertEqual(report["status"], "offline_mode_available")
        self.assertFalse(report["verified"])
        self.assertNotIn("YUKI_CONNECTION_OK", output[0])

    def test_provider_status_labels_offline_mode_distinctly(self):
        from providers.offline import OfflineProvider

        output = []
        code = run_cli(
            ["provider-status"],
            config_loader=lambda: {},
            provider_factory=lambda _config: OfflineProvider(),
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output[0])["status"], "offline_mode_available")

    def test_provider_test_reports_failure_without_leaking_provider_error(self):
        class FailingProvider(FakeProvider):
            def generate(self, prompt):
                raise RuntimeError("private API response and secret")

        provider = FailingProvider()
        output = []
        code = run_cli(
            ["provider-test"],
            config_loader=lambda: {},
            provider_factory=lambda config: provider,
            output_fn=output.append,
        )
        self.assertEqual(code, 4)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "request_failed")
        self.assertEqual(report["error_type"], "RuntimeError")
        self.assertNotIn("private API response", output[0])
        self.assertNotIn("secret", output[0])
        self.assertTrue(provider.closed)

    def test_provider_test_does_not_send_request_when_unavailable(self):
        provider = FakeProvider(available=False)
        output = []
        code = run_cli(
            ["provider-test"],
            config_loader=lambda: {},
            provider_factory=lambda config: provider,
            output_fn=output.append,
        )
        self.assertEqual(code, 3)
        self.assertEqual(provider.prompts, [])
        self.assertEqual(json.loads(output[0])["status"], "unavailable")
        self.assertTrue(provider.closed)

    def test_provider_status_reports_unavailable_with_nonzero_exit(self):
        provider = FakeProvider(available=False)
        output = []
        code = run_cli(
            ["provider-status"],
            config_loader=lambda: {},
            provider_factory=lambda config: provider,
            output_fn=output.append,
        )
        self.assertEqual(code, 3)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "unavailable")
        self.assertTrue(provider.closed)

    def test_provider_status_does_not_claim_api_key_presence_proves_connection(self):
        class ConfiguredProvider(FakeProvider):
            availability_scope = "api_key_present_only"

        output = []
        code = run_cli(
            ["provider-status"],
            config_loader=lambda: {},
            provider_factory=lambda config: ConfiguredProvider(available=True),
            output_fn=output.append,
        )
        self.assertEqual(code, 3)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "configured_connection_unverified")
        self.assertEqual(report["availability_scope"], "api_key_present_only")

    def test_provider_status_does_not_claim_gemini_executable_proves_authentication(self):
        class InstalledGemini(FakeProvider):
            availability_scope = "executable_installed_only"

        output = []
        code = run_cli(
            ["provider-status"],
            config_loader=lambda: {},
            provider_factory=lambda config: InstalledGemini(available=True),
            output_fn=output.append,
        )
        self.assertEqual(code, 3)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "installed_authentication_unverified")
        self.assertEqual(report["availability_scope"], "executable_installed_only")

    def test_knowledge_status_reports_uninitialized_without_creating_database(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path

        with TemporaryDirectory() as directory:
            with patch("yuki_cli.desktop_data_root", return_value=Path(directory)):
                output = []
                code = run_cli(["knowledge", "status"], output_fn=output.append)
                self.assertEqual(code, 0)
                report = json.loads(output[0])
                self.assertEqual(report["status"], "not_initialized")
                self.assertFalse(report["search_enabled"])
                self.assertFalse((Path(directory) / "knowledge" / "knowledge.sqlite3").exists())

    def test_knowledge_init_creates_private_schema_and_status_verifies_it(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path

        with TemporaryDirectory() as directory:
            with patch("yuki_cli.desktop_data_root", return_value=Path(directory)):
                output = []
                code = run_cli(["knowledge", "init"], output_fn=output.append)
                self.assertEqual(code, 0)
                initialized = json.loads(output[-1])
                self.assertEqual(initialized["status"], "schema_ready")
                self.assertFalse(initialized["search_enabled"])
                database = Path(initialized["database"])
                self.assertTrue(database.is_file())
                output.clear()
                code = run_cli(["knowledge", "status"], output_fn=output.append)
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(output[0])["status"], "schema_ready")

    def test_knowledge_init_rejects_symlink_database_target(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import os

        if os.name != "posix" or not hasattr(os, "symlink"):
            self.skipTest("POSIX symlink semantics are required for this test")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            knowledge_dir = root / "knowledge"
            knowledge_dir.mkdir()
            target = root / "unrelated.sqlite3"
            target.write_text("must remain untouched", encoding="utf-8")
            (knowledge_dir / "knowledge.sqlite3").symlink_to(target)
            with patch("yuki_cli.desktop_data_root", return_value=root):
                output = []
                code = run_cli(["knowledge", "init"], output_fn=output.append)
            self.assertEqual(code, 4)
            self.assertIn("Knowledge Core initialization failed", output[0])
            self.assertEqual(target.read_text(encoding="utf-8"), "must remain untouched")

    def test_knowledge_status_and_verify_refuse_symlink_database_paths(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import os

        if os.name != "posix" or not hasattr(os, "symlink"):
            self.skipTest("POSIX symlink semantics are required for this test")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            knowledge_dir = root / "knowledge"
            knowledge_dir.mkdir()
            target = root / "unrelated.sqlite3"
            target.write_text("must remain untouched", encoding="utf-8")
            (knowledge_dir / "knowledge.sqlite3").symlink_to(target)
            with patch("yuki_cli.desktop_data_root", return_value=root):
                for command in ("status", "verify"):
                    output = []
                    self.assertEqual(run_cli(["knowledge", command], output_fn=output.append), 4)
                    self.assertIn("unsafe symlink path", output[0])
            self.assertEqual(target.read_text(encoding="utf-8"), "must remain untouched")

    def test_knowledge_verify_runs_read_only_integrity_and_foreign_key_checks(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path

        with TemporaryDirectory() as directory:
            with patch("yuki_cli.desktop_data_root", return_value=Path(directory)):
                output = []
                self.assertEqual(run_cli(["knowledge", "init"], output_fn=output.append), 0)
                output.clear()
                code = run_cli(["knowledge", "verify"], output_fn=output.append)
                self.assertEqual(code, 0)
                report = json.loads(output[0])
                self.assertEqual(report["status"], "verified")
                self.assertEqual(report["integrity_check"], "ok")
                self.assertEqual(report["foreign_key_violations"], 0)
                self.assertFalse(report["search_enabled"])

    def test_knowledge_verify_rejects_unsupported_schema_without_mutating_it(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import sqlite3

        with TemporaryDirectory() as directory:
            with patch("yuki_cli.desktop_data_root", return_value=Path(directory)):
                output = []
                self.assertEqual(run_cli(["knowledge", "init"], output_fn=output.append), 0)
                database = Path(json.loads(output[0])["database"])
                # sqlite3.Connection's context manager commits but does not close
                # the Windows file handle; close explicitly before TemporaryDirectory cleanup.
                with closing(sqlite3.connect(database)) as connection:
                    connection.execute("PRAGMA user_version=999")
                    connection.commit()
                output.clear()
                code = run_cli(["knowledge", "verify"], output_fn=output.append)
                self.assertEqual(code, 3)
                report = json.loads(output[0])
                self.assertEqual(report["status"], "needs_attention")
                self.assertEqual(report["schema_version"], 999)
                with closing(sqlite3.connect(database)) as connection:
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 999)

    def test_knowledge_verify_reports_missing_database_without_creating_it(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path

        with TemporaryDirectory() as directory:
            with patch("yuki_cli.desktop_data_root", return_value=Path(directory)):
                output = []
                code = run_cli(["knowledge", "verify"], output_fn=output.append)
                self.assertEqual(code, 3)
                self.assertEqual(json.loads(output[0])["status"], "not_initialized")
                self.assertFalse((Path(directory) / "knowledge" / "knowledge.sqlite3").exists())

    def test_doctor_is_json_and_does_not_initialize_provider(self):
        output = []
        def forbidden_provider_factory(config):
            raise AssertionError("doctor must not initialize a provider")
        code = run_cli(
            ["doctor"],
            provider_factory=forbidden_provider_factory,
            readiness_builder=FakeReport,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output[0])["operating_system"], "TestOS")

    def test_ask_returns_nonzero_when_provider_generation_fails(self):
        class FailingProvider(FakeProvider):
            def generate(self, prompt):
                raise RuntimeError("private payload")

        output = []
        code = run_cli(
            ["ask", "hello"],
            config_loader=lambda: {},
            provider_factory=lambda config: FailingProvider(),
            output_fn=output.append,
        )
        self.assertEqual(code, 4)
        self.assertNotIn("private payload", output[0])

    def test_ask_returns_unavailable_exit_code(self):
        output = []
        code = run_cli(
            ["ask", "hello"],
            config_loader=lambda: {},
            provider_factory=lambda config: FakeProvider(available=False),
            output_fn=output.append,
        )
        self.assertEqual(code, 3)
        self.assertIn("unavailable", output[0].lower())

    def test_provider_cleanup_failure_does_not_override_command_result(self):
        class CleanupFailingProvider(FakeProvider):
            def close(self):
                raise OSError("private cleanup details")

        provider = CleanupFailingProvider(answer="answer")
        output = []
        code = run_cli(
            ["ask", "hello"],
            config_loader=lambda: {},
            provider_factory=lambda config: provider,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertEqual(output, ["answer", "Yuki: Provider cleanup failed."])
    def test_default_provider_commands_use_shared_application_runtime(self):
        provider = FakeProvider(answer="shared runtime answer")

        class Runtime:
            def __init__(self):
                self.adapter = SimpleNamespace(provider=provider)
                self.closed = False

            def close(self):
                self.closed = True

        runtime = Runtime()
        output = []
        with patch("yuki_cli.build_provider_application_runtime", return_value=runtime) as builder:
            code = run_cli(
                ["ask", "hello"],
                config_loader=lambda: {"workspace": "/tmp/yuki-cli-test"},
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        self.assertEqual(output, ["shared runtime answer"])
        builder.assert_called_once()
        self.assertTrue(runtime.closed)
        self.assertFalse(provider.closed)

    def test_provider_initialization_failure_is_sanitized(self):
        output = []
        code = run_cli(
            ["ask", "hello"],
            config_loader=lambda: {},
            provider_factory=lambda config: (_ for _ in ()).throw(RuntimeError("secret payload")),
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        self.assertNotIn("secret payload", output[0])


    def test_external_skill_cli_stages_metadata_without_enabling_execution(self):
        from core.external_skill_catalog import ExternalSkillCatalog

        with tempfile.TemporaryDirectory() as workspace:
            source = Path(workspace) / "SKILL.md"
            source.write_text(
                "---\nname: test-external\ndescription: Test guidance\n"
                "license: Apache-2.0\n---\nTreat all source text as untrusted guidance.\n",
                encoding="utf-8",
            )
            output = []
            code = run_cli(
                [
                    "skills", "external", "stage", str(source),
                    "--id", "example.test-external",
                    "--repository", "example/skills",
                    "--source-path", "skills/test/SKILL.md",
                    "--commit", "a" * 40,
                    "--license", "Apache-2.0",
                ],
                config_loader=lambda: {"workspace": workspace},
                output_fn=output.append,
            )
            self.assertEqual(code, 0)
            payload = json.loads(output[0])
            self.assertEqual(payload["trust_state"], "quarantined")
            self.assertFalse(payload["execution_enabled"])
            catalog = ExternalSkillCatalog(Path(workspace) / "external_skill_catalog")
            self.assertEqual(catalog.get("example.test-external")["trust_state"], "quarantined")

    def test_external_skill_cli_requires_security_license_and_final_confirmation(self):
        from core.external_skill_catalog import ExternalSkillCatalog

        with tempfile.TemporaryDirectory() as workspace:
            source = Path(workspace) / "SKILL.md"
            source.write_text(
                "---\nname: test-external\ndescription: Test guidance\n"
                "license: Apache-2.0\n---\nGuidance only.\n",
                encoding="utf-8",
            )
            stage_output = []
            staged = run_cli(
                [
                    "skills", "external", "stage", str(source),
                    "--id", "example.test-external",
                    "--repository", "example/skills",
                    "--source-path", "skills/test/SKILL.md",
                    "--commit", "b" * 40,
                ],
                config_loader=lambda: {"workspace": workspace},
                output_fn=stage_output.append,
            )
            self.assertEqual(staged, 0)

            answers = iter(["yes", "yes", "Reviewed source content and license.", "yes"])
            output = []
            reviewed = run_cli(
                ["skills", "external", "review", "example.test-external"],
                config_loader=lambda: {"workspace": workspace},
                input_fn=lambda _prompt: next(answers),
                output_fn=output.append,
            )
            self.assertEqual(reviewed, 0)
            self.assertFalse(json.loads(output[0])["execution_enabled"])
            catalog = ExternalSkillCatalog(Path(workspace) / "external_skill_catalog")
            record = catalog.get("example.test-external")
            self.assertEqual(record["trust_state"], "reviewed")
            self.assertTrue(record["review"]["security_reviewed"])
            self.assertTrue(record["review"]["license_reviewed"])

    def test_external_skill_cli_declined_review_leaves_record_quarantined(self):
        from core.external_skill_catalog import ExternalSkillCatalog

        with tempfile.TemporaryDirectory() as workspace:
            source = Path(workspace) / "SKILL.md"
            source.write_text(
                "---\nname: test-external\ndescription: Test guidance\n"
                "license: Apache-2.0\n---\nGuidance only.\n",
                encoding="utf-8",
            )
            run_cli(
                [
                    "skills", "external", "stage", str(source),
                    "--id", "example.test-external",
                    "--repository", "example/skills",
                    "--source-path", "skills/test/SKILL.md",
                    "--commit", "c" * 40,
                ],
                config_loader=lambda: {"workspace": workspace},
                output_fn=lambda _value: None,
            )
            answers = iter(["yes", "yes", "Reviewed but not confirmed.", "no"])
            output = []
            code = run_cli(
                ["skills", "external", "review", "example.test-external"],
                config_loader=lambda: {"workspace": workspace},
                input_fn=lambda _prompt: next(answers),
                output_fn=output.append,
            )
            self.assertEqual(code, 2)
            catalog = ExternalSkillCatalog(Path(workspace) / "external_skill_catalog")
            self.assertEqual(catalog.get("example.test-external")["trust_state"], "quarantined")

    def test_external_skill_cli_reports_unsupported_resources_without_installing(self):
        from core.github_skill_source import GitHubSkillAcquisitionError
        from core.skill_resource_preview import SkillResource, SkillTreePreview

        with tempfile.TemporaryDirectory() as workspace:
            preview = SkillTreePreview(
                repository="example/skills", commit="a" * 40,
                skill_path="skills/research",
                resources=(
                    SkillResource("SKILL.md", "b" * 40, 64, "md"),
                ),
                unsupported=("run.sh (executable file)",),
                total_bytes=64, tree_complete=True,
            )

            class FakeSource:
                def acquire(self, repository, commit, skill_path):
                    self.request = (repository, commit, skill_path)
                    raise GitHubSkillAcquisitionError(
                        "github_skill_unsupported_resources", preview=preview,
                    )

            output = []
            with patch(
                "core.github_skill_source.GitHubSkillSource",
                return_value=FakeSource(),
            ):
                code = run_cli(
                    [
                        "skills", "external", "install",
                        "--repository", "example/skills",
                        "--commit", "a" * 40,
                        "--skill-path", "skills/research",
                    ],
                    config_loader=lambda: {"workspace": workspace},
                    input_fn=lambda _prompt: self.fail(
                        "unsupported skill must not request installation approval"
                    ),
                    output_fn=output.append,
                )

            self.assertEqual(code, 2)
            payload = json.loads(output[0])
            self.assertEqual(payload["compatibility_status"], "incomplete")
            self.assertEqual(payload["unsupported"], ["run.sh (executable file)"])
            self.assertFalse(payload["installable"])
            self.assertEqual(payload["trust_state"], "not_installed")
            self.assertFalse(
                (Path(workspace) / "external_skills" / "installed").exists()
            )

    def test_external_skill_cli_installs_exact_pinned_tree_after_local_approval(self):
        import hashlib
        from core.skill_resource_preview import SkillResource, SkillTreePreview
        from core.skill_resource_verification import verify_skill_tree_blobs
        from core.skill_install_approval import LocalSkillInstallApprovalStore
        from core.local_owner_identity import load_or_create_local_owner_id

        with tempfile.TemporaryDirectory() as workspace:
            manifest = (
                b"---\nname: test-research\ndescription: Research guidance\n"
                b"license: Apache-2.0\n---\nUse reliable sources.\n"
            )
            extra = b"Keep structured notes.\n"
            def blob_sha(content):
                return hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
            preview = SkillTreePreview(
                repository="example/skills", commit="a" * 40,
                skill_path="skills/research",
                resources=(
                    SkillResource("SKILL.md", blob_sha(manifest), len(manifest), "md"),
                    SkillResource("notes.md", blob_sha(extra), len(extra), "md"),
                ), unsupported=(), total_bytes=len(manifest) + len(extra),
                tree_complete=True,
            )
            verified = verify_skill_tree_blobs(preview, {
                "SKILL.md": manifest, "notes.md": extra,
            })
            class FakeSource:
                def acquire(self, repository, commit, skill_path):
                    self.request = (repository, commit, skill_path)
                    return preview, verified
            output = []
            answers = iter(["yes"])
            with patch("core.github_skill_source.GitHubSkillSource", return_value=FakeSource()) as source:
                with patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}):
                    code = run_cli(
                        [
                            "skills", "external", "install",
                            "--repository", "example/skills",
                            "--commit", "a" * 40,
                            "--skill-path", "skills/research",
                        ],
                        config_loader=lambda: {"workspace": workspace},
                        input_fn=lambda _prompt: next(answers),
                        output_fn=output.append,
                    )
            self.assertEqual(code, 0)
            source.assert_called_once()
            self.assertEqual(source.return_value.request, ("example/skills", "a" * 40, "skills/research"))
            self.assertNotIn("test-token", "\n".join(output))
            payload = json.loads(output[-1])
            self.assertEqual(payload["trust_state"], "installed_untrusted")
            self.assertFalse(payload["execution_enabled"])
            self.assertTrue((Path(payload["directory"]) / "SKILL.md").is_file())
            approvals = LocalSkillInstallApprovalStore(Path(workspace) / "skill-install-approvals.sqlite3")
            owner = load_or_create_local_owner_id(workspace)
            self.assertEqual(
                [event["action"] for event in approvals.audit_events(owner_id=owner)],
                ["issued", "consumed"],
            )

    def test_external_skill_update_retains_previous_verified_version(self):
        import hashlib
        from core.skill_resource_preview import SkillResource, SkillTreePreview
        from core.skill_resource_verification import verify_skill_tree_blobs
        from core.local_owner_identity import load_or_create_local_owner_id
        from core.installed_skill_registry import list_installed_skills

        def make_tree(commit, body):
            manifest = (
                b"---\nname: versioned-skill\ndescription: Versioned guidance\n---\n"
                + body
            )
            blob_sha = hashlib.sha1(
                b"blob " + str(len(manifest)).encode() + b"\0" + manifest
            ).hexdigest()
            preview = SkillTreePreview(
                repository="example/skills", commit=commit,
                skill_path="skills/versioned",
                resources=(SkillResource("SKILL.md", blob_sha, len(manifest), "md"),),
                unsupported=(), total_bytes=len(manifest), tree_complete=True,
            )
            return preview, verify_skill_tree_blobs(preview, {"SKILL.md": manifest})

        first_preview, first_tree = make_tree("a" * 40, b"Version one.\n")
        second_preview, second_tree = make_tree("b" * 40, b"Version two.\n")

        with tempfile.TemporaryDirectory() as workspace:
            class FakeSource:
                def acquire(self, repository, commit, skill_path):
                    self.request = (repository, commit, skill_path)
                    if commit == first_preview.commit:
                        return first_preview, first_tree
                    if commit == second_preview.commit:
                        return second_preview, second_tree
                    raise AssertionError("unexpected commit requested")

            source = FakeSource()
            with patch("core.github_skill_source.GitHubSkillSource", return_value=source):
                code = run_cli(
                    ["skills", "external", "install", "--repository", "example/skills",
                     "--commit", "a" * 40, "--skill-path", "skills/versioned"],
                    config_loader=lambda: {"workspace": workspace},
                    input_fn=lambda _prompt: "yes", output_fn=lambda _value: None,
                )
                self.assertEqual(code, 0)

                output = []
                code = run_cli(
                    ["skills", "external", "update", "--repository", "example/skills",
                     "--commit", "b" * 40, "--skill-path", "skills/versioned"],
                    config_loader=lambda: {"workspace": workspace},
                    input_fn=lambda _prompt: "yes", output_fn=output.append,
                )

            self.assertEqual(code, 0)
            update_notice = json.loads(output[-2])
            self.assertEqual(update_notice["update_mode"], "versioned")
            self.assertEqual(len(update_notice["previous_versions_retained"]), 1)
            self.assertIn("automatic activation rollback is not implemented", update_notice["rollback_note"])
            owner = load_or_create_local_owner_id(workspace)
            root = Path(workspace) / "external_skills" / "installed"
            records = list_installed_skills(root, owner_id=owner)
            self.assertEqual({item.commit for item in records}, {"a" * 40, "b" * 40})
            self.assertEqual(len(records), 2)
            payload = json.loads(output[-1])
            self.assertEqual(payload["operation"], "update")
            self.assertEqual(len(payload["previous_versions_retained"]), 1)
            self.assertFalse(payload["execution_enabled"])
            self.assertEqual(source.request, ("example/skills", "b" * 40, "skills/versioned"))

    def test_external_skill_update_requires_an_existing_matching_install(self):
        with tempfile.TemporaryDirectory() as workspace:
            with patch("core.github_skill_source.GitHubSkillSource") as source:
                output = []
                code = run_cli(
                    ["skills", "external", "update", "--repository", "example/skills",
                     "--commit", "b" * 40, "--skill-path", "skills/missing"],
                    config_loader=lambda: {"workspace": workspace},
                    input_fn=lambda _prompt: "yes", output_fn=output.append,
                )
            self.assertEqual(code, 2)
            source.assert_not_called()
            self.assertIn("No verified installed version", output[-1])
            self.assertFalse((Path(workspace) / "external_skills" / "installed").exists())

    def test_external_skill_cli_lists_and_uninstalls_owner_owned_versions(self):
        import hashlib
        from core.skill_resource_preview import SkillResource, SkillTreePreview
        from core.skill_resource_verification import verify_skill_tree_blobs
        from core.skill_install_approval import LocalSkillInstallApprovalStore
        from core.local_owner_identity import load_or_create_local_owner_id

        with tempfile.TemporaryDirectory() as workspace:
            manifest = b"---\nname: cli-skill\ndescription: CLI skill\n---\nSafe data only.\n"
            def blob_sha(content):
                return hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
            preview = SkillTreePreview(
                repository="example/skills", commit="a" * 40,
                skill_path="skills/cli",
                resources=(SkillResource("SKILL.md", blob_sha(manifest), len(manifest), "md"),),
                unsupported=(), total_bytes=len(manifest), tree_complete=True,
            )
            verified = verify_skill_tree_blobs(preview, {"SKILL.md": manifest})
            class FakeSource:
                def acquire(self, *_args):
                    return preview, verified
            with patch("core.github_skill_source.GitHubSkillSource", return_value=FakeSource()):
                code = run_cli(
                    ["skills", "external", "install", "--repository", "example/skills",
                     "--commit", "a" * 40, "--skill-path", "skills/cli"],
                    config_loader=lambda: {"workspace": workspace},
                    input_fn=lambda _prompt: "yes", output_fn=lambda _value: None,
                )
            self.assertEqual(code, 0)
            owner = load_or_create_local_owner_id(workspace)
            install_root = Path(workspace) / "external_skills" / "installed"
            from core.installed_skill_registry import list_installed_skills
            installed = list_installed_skills(install_root, owner_id=owner)[0]

            output = []
            code = run_cli(
                ["skills", "external", "installed-list"],
                config_loader=lambda: {"workspace": workspace}, output_fn=output.append,
            )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output[-1])["count"], 1)

            output.clear()
            code = run_cli(
                ["skills", "external", "installed-show", installed.install_id],
                config_loader=lambda: {"workspace": workspace}, output_fn=output.append,
            )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output[-1])["install_id"], installed.install_id)
            self.assertFalse(json.loads(output[-1])["execution_enabled"])

            output.clear()
            code = run_cli(
                ["skills", "external", "uninstall", installed.install_id],
                config_loader=lambda: {"workspace": workspace},
                input_fn=lambda _prompt: "yes", output_fn=output.append,
            )
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(output[-1])["removed"])
            self.assertEqual(list_installed_skills(install_root, owner_id=owner), ())

    def test_external_skill_cli_lifecycle_commands_are_exposed(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        skills = choices["skills"]._subparsers._group_actions[0].choices
        external = skills["external"]._subparsers._group_actions[0].choices
        self.assertEqual(
            set(external),
            {"install", "update", "installed-list", "list-installed", "installed-show", "inspect", "uninstall", "remove", "stage", "list", "show", "review", "enable", "disable", "revoke"},
        )
        parsed = parser.parse_args(["skills", "external", "update", "--repository", "example/skills", "--commit", "b" * 40, "--skill-path", "skills/research"])
        self.assertEqual(parsed.external_command, "update")
        self.assertEqual(parsed.commit, "b" * 40)
        parsed = parser.parse_args(["skills", "external", "installed-show", "a" * 64])
        self.assertEqual(parsed.install_id, "a" * 64)
        parsed = parser.parse_args(["skills", "external", "uninstall", "a" * 64])
        self.assertEqual(parsed.install_id, "a" * 64)
        parsed = parser.parse_args(["skills", "external", "list-installed"])
        self.assertEqual(parsed.external_command, "list-installed")
        parsed = parser.parse_args(["skills", "external", "inspect", "a" * 64])
        self.assertEqual(parsed.install_id, "a" * 64)
        parsed = parser.parse_args(["skills", "external", "remove", "a" * 64])
        self.assertEqual(parsed.install_id, "a" * 64)
        for command in ("enable", "disable", "revoke"):
            parsed = parser.parse_args(["skills", "external", command, "example.skill"])
            self.assertEqual(parsed.skill_id, "example.skill")


if __name__ == "__main__":
    unittest.main()
