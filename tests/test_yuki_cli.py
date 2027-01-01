import json
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from yuki_cli import build_parser, run_cli


class FakeProvider:
    def __init__(self, available=True, answer="hello"):
        self.available = available
        self.answer = answer
        self.prompts = []

    def is_available(self):
        return self.available

    def generate(self, prompt):
        self.prompts.append(prompt)
        return self.answer


class FakeReport:
    def to_dict(self):
        return {"operating_system": "TestOS", "capabilities": {}}


class YukiCliTests(unittest.TestCase):
    def test_production_release_gate_is_exposed_and_never_claims_ready(self):
        output = []
        code = run_cli(["release", "gate"], output_fn=output.append)
        self.assertEqual(code, 3)
        self.assertEqual(len(output), 1)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(report["production_ready"])
        self.assertFalse(report["evidence_accepted"])
        self.assertEqual(report["verified_count"], 0)
        self.assertTrue(all(
            item["status"] == "not_verified" for item in report["requirements"]
        ))

    def test_release_gate_command_is_exposed_in_cli_parser(self):
        args = build_parser().parse_args(["release", "gate"])
        self.assertEqual(args.command, "release")
        self.assertEqual(args.release_command, "gate")

    def test_agent_catalog_list_returns_100_bounded_profiles_without_execution(self):
        output = []
        code = run_cli(["agents", "catalog", "list"], output_fn=output.append)
        self.assertEqual(code, 0)
        profiles = json.loads(output[0])
        self.assertEqual(len(profiles), 100)
        self.assertEqual(len({item["agent_id"] for item in profiles}), 100)
        self.assertEqual(
            {item["family"] for item in profiles},
            {"research", "coding", "testing", "reporting"},
        )
        self.assertTrue(all(item["focus"] for item in profiles))

    def test_agent_catalog_list_command_is_exposed_in_parser(self):
        args = build_parser().parse_args(["agents", "catalog", "list"])
        self.assertEqual(args.command, "agents")
        self.assertEqual(args.agent_command, "catalog")
        self.assertEqual(args.catalog_command, "list")

    def test_agent_readiness_command_reports_catalog_without_claiming_execution(self):
        output = []
        code = run_cli(["agents", "readiness"], output_fn=output.append)
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertEqual(report["total"], 100)
        self.assertEqual(report["counts"], {
            "planned": 100, "registered": 0, "validated": 0,
        })
        self.assertEqual(report["executable_count"], 0)
        self.assertEqual(report["evidence_source"], "none_supplied")
        self.assertTrue(all(not item["executable"] for item in report["entries"]))

    def test_agent_readiness_command_is_exposed_in_parser(self):
        args = build_parser().parse_args(["agents", "readiness"])
        self.assertEqual(args.command, "agents")
        self.assertEqual(args.agent_command, "readiness")

    def test_agent_spec_validate_command_checks_dependency_order(self):
        import tempfile
        from pathlib import Path

        document = [
            {"spec_id": "report", "role": "reporter", "instructions": "Summarize.", "dependencies": ["research"]},
            {"spec_id": "research", "role": "researcher", "instructions": "Collect evidence."},
        ]
        with tempfile.TemporaryDirectory() as directory:
            spec_file = Path(directory) / "specs.json"
            spec_file.write_text(json.dumps(document), encoding="utf-8")
            output = []
            code = run_cli(["agents", "spec", "validate", str(spec_file)], output_fn=output.append)
        self.assertEqual(code, 0, output)
        report = json.loads(output[0])
        self.assertEqual(report["execution_order"], ["research", "report"])
        self.assertFalse(report["authorization_granted"])
        self.assertFalse(report["execution_started"])

    def test_agent_spec_validate_rejects_invalid_graph(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            spec_file = Path(directory) / "specs.json"
            spec_file.write_text(json.dumps([
                {"spec_id": "a", "role": "worker", "instructions": "A.", "dependencies": ["missing"]}
            ]), encoding="utf-8")
            output = []
            code = run_cli(["agents", "spec", "validate", str(spec_file)], output_fn=output.append)
        self.assertEqual(code, 4)
        self.assertIn("ValueError", output[0])

    def test_agent_spec_validate_rejects_duplicate_json_keys(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            spec_file = Path(directory) / "specs.json"
            spec_file.write_text(
                '[{"spec_id":"first","spec_id":"second","role":"worker","instructions":"Read only."}]',
                encoding="utf-8",
            )
            output = []
            code = run_cli(["agents", "spec", "validate", str(spec_file)], output_fn=output.append)
        self.assertEqual(code, 4)
        self.assertIn("ValueError", output[0])

    def test_agent_spec_validate_rejects_non_finite_json_constants(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            spec_file = Path(directory) / "specs.json"
            spec_file.write_text(
                '[{"spec_id":"safe","role":"worker","instructions":"Read only.","budget":{"max_tokens":NaN}}]',
                encoding="utf-8",
            )
            output = []
            code = run_cli(["agents", "spec", "validate", str(spec_file)], output_fn=output.append)
        self.assertEqual(code, 4)
        self.assertIn("ValueError", output[0])

    def test_agent_spec_validate_parser(self):
        args = build_parser().parse_args(["agents", "spec", "validate", "specs.json"])
        self.assertEqual(args.agent_command, "spec")
        self.assertEqual(args.agent_spec_command, "validate")

    def test_web_command_uses_authenticated_launcher(self):
        output = []
        with patch("api.launcher.main", return_value=None) as launcher:
            code = run_cli(["web"], output_fn=output.append)
        self.assertEqual(code, 0)
        launcher.assert_called_once_with()
        self.assertEqual(output, [])

    def test_web_command_reports_optional_server_setup_failure(self):
        output = []
        with patch("api.launcher.main", side_effect=SystemExit(
            "Install the optional web server."
        )):
            code = run_cli(["web"], output_fn=output.append)
        self.assertEqual(code, 2)
        self.assertEqual(output, ["Install the optional web server."])

    def test_intelligence_benchmarks_command_is_read_only_and_unscored(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        intelligence = choices["intelligence"]._subparsers._group_actions[0].choices
        self.assertIn("benchmarks", intelligence)
        output = []
        code = run_cli(
            ["intelligence", "benchmarks"],
            config_loader=lambda: (_ for _ in ()).throw(
                AssertionError("benchmark catalog must not load provider configuration")
            ),
            provider_factory=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("benchmark catalog must not initialize a provider")
            ),
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "measurement_plan_only")
        self.assertFalse(report["agi_claim"])
        self.assertFalse(report["asi_claim"])
        self.assertTrue(all(item["score"] is None for item in report["dimensions"]))

    def test_intelligence_status_command_is_exposed_and_read_only(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        intelligence_choices = choices["intelligence"]._subparsers._group_actions[0].choices
        self.assertIn("status", intelligence_choices)
        report = {
            "read_only": True,
            "network_requests_performed": False,
            "tool_execution_enabled": False,
            "agi_claim": False,
            "asi_claim": False,
        }
        output = []
        with patch("intelligence.status.build_intelligence_status", return_value=report) as build:
            code = run_cli(
                ["intelligence", "status"],
                config_loader=lambda: {"provider": "offline"},
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        build.assert_called_once_with({"provider": "offline"})
        self.assertEqual(json.loads(output[0]), report)

    def test_intelligence_status_does_not_initialize_a_provider(self):
        output = []
        with patch("intelligence.status.build_intelligence_status", return_value={"agi_claim": False}):
            code = run_cli(
                ["intelligence", "status"],
                config_loader=lambda: {"provider": "offline"},
                provider_factory=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                    AssertionError("status must not initialize a provider")
                ),
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output[0]), {"agi_claim": False})

    def test_local_memory_commands_are_exposed_with_explicit_consent(self):
        consent = build_parser().parse_args(["memory", "consent", "enable"])
        self.assertEqual(consent.command, "memory")
        self.assertEqual(consent.memory_command, "consent")
        self.assertEqual(consent.memory_consent_command, "enable")
        remember = build_parser().parse_args(["memory", "remember", "A saved preference", "--category", "preference"])
        self.assertEqual(remember.memory_command, "remember")
        self.assertEqual(remember.category, "preference")
        listing = build_parser().parse_args(["memory", "list", "--limit", "10"])
        self.assertEqual(listing.limit, 10)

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

    def test_provider_test_reports_failure_without_leaking_provider_error(self):
        class FailingProvider(FakeProvider):
            def generate(self, prompt):
                raise RuntimeError("private API response and secret")

        output = []
        code = run_cli(
            ["provider-test"],
            config_loader=lambda: {},
            provider_factory=lambda config: FailingProvider(),
            output_fn=output.append,
        )
        self.assertEqual(code, 4)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "request_failed")
        self.assertEqual(report["error_type"], "RuntimeError")
        self.assertNotIn("private API response", output[0])
        self.assertNotIn("secret", output[0])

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

    def test_doctor_includes_provider_setup_without_live_request(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: {"provider": "openai", "openai_model": "model-x"},
            provider_factory=lambda _config: (_ for _ in ()).throw(
                AssertionError("doctor must not initialize a provider")
            ),
            readiness_builder=FakeReport,
            provider_readiness_builder=lambda _config: {
                "provider": "openai", "status": "needs_setup",
                "verified": False, "detail": "Set OPENAI_API_KEY.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertEqual(report["provider"]["status"], "needs_setup")
        self.assertFalse(report["provider"]["verified"])

    def test_doctor_reports_invalid_provider_configuration(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: {"provider": "unknown"},
            readiness_builder=FakeReport,
            provider_readiness_builder=lambda _config: {
                "provider": "unknown", "status": "invalid_configuration",
                "verified": False, "detail": "Unsupported provider.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        self.assertEqual(
            json.loads(output[0])["provider"]["status"], "invalid_configuration"
        )

    def test_doctor_configuration_failure_is_sanitized(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: (_ for _ in ()).throw(
                RuntimeError("private config path and credentials")
            ),
            readiness_builder=FakeReport,
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        self.assertEqual(
            json.loads(output[0])["provider"]["status"], "configuration_error"
        )
        self.assertNotIn("private config path", output[0])
        self.assertNotIn("credentials", output[0])

    def test_doctor_strict_fails_when_provider_needs_setup(self):
        output = []
        code = run_cli(
            ["doctor", "--strict"],
            config_loader=lambda: {"provider": "openai"},
            readiness_builder=FakeReport,
            provider_readiness_builder=lambda _config: {
                "provider": "openai", "status": "needs_setup",
                "verified": False, "detail": "Provider credentials are missing.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        report = json.loads(output[0])
        self.assertEqual(report["readiness_gate"]["mode"], "strict")
        self.assertFalse(report["readiness_gate"]["passed"])
        self.assertEqual(
            report["readiness_gate"]["blocking_reasons"], ["provider_setup_required"]
        )

    def test_doctor_informational_mode_allows_missing_provider_setup(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: {"provider": "openai"},
            readiness_builder=FakeReport,
            provider_readiness_builder=lambda _config: {
                "provider": "openai", "status": "needs_setup",
                "verified": False, "detail": "Provider credentials are missing.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertEqual(report["readiness_gate"]["mode"], "informational")
        self.assertTrue(report["readiness_gate"]["passed"])

    def test_doctor_strict_option_is_exposed_in_cli_parser(self):
        from yuki_cli import build_parser
        parsed = build_parser().parse_args(["doctor", "--strict"])
        self.assertTrue(parsed.strict)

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



    def test_external_skill_cli_stages_quarantined_metadata(self):
        from core.external_skill_catalog import ExternalSkillCatalog
        from core.local_owner_identity import load_or_create_local_owner_id
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "SKILL.md"
            source.write_text("---\nname: safe-guidance\ndescription: Guidance only\n---\nUntrusted text.\n", encoding="utf-8")
            output = []
            with patch.dict("os.environ", {"YUKI_HOME": root}), patch(
                "yuki_cli.importlib.util.find_spec", return_value=None
            ):
                code = run_cli(["skills", "external", "stage", str(source),
                    "--id", "example.safe-guidance", "--repository", "example/skills",
                    "--source-path", "skills/safe/SKILL.md", "--commit", "a" * 40],
                    config_loader=lambda: {"workspace": root}, output_fn=output.append)
            self.assertEqual(code, 0)
            payload = json.loads(output[0])
            self.assertEqual(payload["trust_state"], "quarantined")
            self.assertFalse(payload["execution_enabled"])
            owner = load_or_create_local_owner_id(root)
            with patch.dict("os.environ", {"YUKI_HOME": root}):
                catalog = ExternalSkillCatalog(owner_id=owner)
                self.assertEqual(catalog.get("example.safe-guidance")["trust_state"], "quarantined")


    def test_external_skill_cli_github_update_reports_dependency_inventory(self):
        from core.external_skill_catalog import ExternalSkillCatalog
        from core.local_owner_identity import load_or_create_local_owner_id
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as root:
            original = Path(root) / "original.md"
            original.write_text("---\nname: safe-guidance\ndescription: Guidance only\n---\nOriginal.\n", encoding="utf-8")
            owner = load_or_create_local_owner_id(root)
            with patch.dict("os.environ", {"YUKI_HOME": root}):
                catalog = ExternalSkillCatalog(owner_id=owner)
                catalog.stage(original, skill_id="example.safe-guidance",
                    repository="example/skills", source_path="skills/safe/SKILL.md",
                    commit="a" * 40, actor=owner)
            provenance = {
                "repository": "example/skills", "path": "skills/safe/SKILL.md",
                "commit": "b" * 40, "pack": {"license": "MIT"},
                "dependency_manifest_inventory": {"status": "unknown", "paths": ["skills/safe/requirements.txt"]},
                "unsupported_tree_entries": ["skills/safe/run.sh"],
            }
            raw = b"---\nname: safe-guidance\ndescription: Guidance only\n---\nUpdated.\n"
            output = []
            with patch.dict("os.environ", {"YUKI_HOME": root}), patch(
                "yuki_cli.importlib.util.find_spec", return_value=None
            ), patch("core.github_skill_importer.fetch_pinned_skill", return_value=(provenance, raw)):
                code = run_cli(["skills", "external", "update", "--id", "example.safe-guidance",
                    "--repository", "example/skills", "--source-path", "skills/safe/SKILL.md",
                    "--commit", "b" * 40], config_loader=lambda: {"workspace": root},
                    input_fn=lambda _prompt: "y", output_fn=output.append)
            self.assertEqual(code, 0)
            payload = json.loads(output[0])
            self.assertEqual(payload["dependency_manifest_inventory"]["status"], "unknown")
            self.assertEqual(payload["unsupported_tree_entries"], ["skills/safe/run.sh"])
            self.assertFalse(payload["execution_enabled"])


    def test_external_skill_cli_exposes_complete_metadata_lifecycle(self):
        from yuki_cli import build_parser
        parser = build_parser()
        commands = parser._subparsers._group_actions[0].choices["skills"]
        external = commands._subparsers._group_actions[0].choices["external"]
        names = set(external._subparsers._group_actions[0].choices)
        self.assertTrue({"stage", "list", "show", "inspect", "update",
                         "remove", "review", "enable", "disable", "revoke"} <= names)


    def test_specialist_catalog_list_is_read_only_and_does_not_initialize_provider(self):
        output = []

        def forbidden(*_args, **_kwargs):
            raise AssertionError("catalog inspection must not load provider configuration")

        code = run_cli(
            ["agents", "catalog", "list"],
            config_loader=forbidden,
            provider_factory=forbidden,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        profiles = json.loads(output[0])
        self.assertEqual(len(profiles), 100)
        self.assertEqual(len({item["agent_id"] for item in profiles}), 100)
        self.assertEqual(
            {item["family"] for item in profiles},
            {"research", "coding", "testing", "reporting"},
        )

    def test_specialist_catalog_command_is_exposed_in_cli_parser(self):
        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        self.assertIn("agents", choices)
        self.assertIn("catalog", choices["agents"]._subparsers._group_actions[0].choices)
        self.assertIn(
            "list",
            choices["agents"]._subparsers._group_actions[0].choices["catalog"]._subparsers._group_actions[0].choices,
        )

    def test_device_agent_parser_exposes_safe_heartbeat_options(self):
        args = build_parser().parse_args([
            "device-agent", "--endpoint", "https://yuki.example.test",
            "--device-id", "device-123", "--interval", "45", "--once",
        ])
        self.assertEqual(args.command, "device-agent")
        self.assertEqual(args.endpoint, "https://yuki.example.test")
        self.assertEqual(args.device_id, "device-123")
        self.assertEqual(args.interval, 45)
        self.assertTrue(args.once)

    def test_device_agent_requires_device_id_without_loading_provider(self):
        output = []
        with patch.dict("os.environ", {}, clear=True):
            code = run_cli(
                ["device-agent", "--endpoint", "https://yuki.example.test"],
                output_fn=output.append,
                config_loader=lambda: self.fail("device agent must validate arguments before loading config"),
                provider_factory=lambda config: self.fail("device agent must not initialize provider"),
            )
        self.assertEqual(code, 2)
        self.assertTrue(any("--device-id" in line for line in output))
        self.assertFalse(any("YUKI_DEVICE_TOKEN" in line for line in output))

    def test_device_credential_store_parser_is_explicit_and_secret_free(self):
        args = build_parser().parse_args([
            "device-credentials", "store", "--device-id", "device-123",
        ])
        self.assertEqual(args.command, "device-credentials")
        self.assertEqual(args.device_credentials_command, "store")
        self.assertEqual(args.device_id, "device-123")
        self.assertFalse(args.replace)

    def test_device_credential_import_uses_hidden_prompt_and_never_echoes_token(self):
        output = []
        token = "x" * 32
        with patch("core.device_credential_store.DeviceCredentialStore") as store_type, \
             patch("core.local_owner_identity.load_or_create_local_owner_id", return_value="local-owner"):
            code = run_cli(
                ["device-credentials", "store", "--device-id", "device-123"],
                config_loader=lambda: {"workspace": None},
                password_input=lambda _prompt: token,
                output_fn=output.append,
            )
        self.assertEqual(code, 0, output)
        store_type.assert_called_once_with("local-owner")
        store_type.return_value.store_token.assert_called_once_with(
            "device-123", token, replace=False,
        )
        self.assertNotIn(token, output[0])

    def test_device_credential_removal_requires_interactive_confirmation(self):
        output = []
        with patch("core.device_credential_store.DeviceCredentialStore") as store_type, \
             patch("core.local_owner_identity.load_or_create_local_owner_id", return_value="local-owner"):
            code = run_cli(
                ["device-credentials", "remove", "--device-id", "device-123"],
                config_loader=lambda: {"workspace": None},
                input_fn=lambda _prompt: "DELETE",
                output_fn=output.append,
            )
        self.assertEqual(code, 0, output)
        store_type.return_value.delete_token.assert_called_once_with(
            "device-123", confirmed=True,
        )
        self.assertIs(json.loads(output[0])["deleted"], True)


    def test_operational_awareness_reads_redacted_local_task_summaries(self):
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore

        with tempfile.TemporaryDirectory() as root:
            store = WorkflowRunStore(str(Path(root) / "yuki_tasks.sqlite3"))
            runtime = TaskRuntime(
                store,
                authorize=lambda actor, action, _task: (
                    actor == "local-operator" and action == "task:create"
                ),
            )
            runtime.enqueue(
                actor_id="local-operator",
                idempotency_key="awareness-private-task",
                name="private-review",
                steps=[{"name": "review", "action": "emit",
                        "argument": "PRIVATE_CUSTOMER_PAYLOAD",
                        "requires_approval": False}],
            )
            output = []
            code = run_cli(
                ["awareness", "--goal", "Finish safely", "--limit", "10"],
                config_loader=lambda: {"workspace": root},
                provider_factory=lambda _config: self.fail("awareness must not initialize provider"),
                output_fn=output.append,
            )
            self.assertEqual(code, 0)
            report = json.loads(output[0])
            self.assertEqual(report["snapshot"]["current_goal"], "Finish safely")
            self.assertEqual(report["sources"]["authorized_task_summaries"], 1)
            self.assertFalse(report["sources"]["worker_registry_connected"])
            self.assertFalse(report["mutations_performed"])
            self.assertFalse(report["provider_initialized"])
            self.assertIn("1 tasks", " ".join(report["snapshot"]["known_context"]))
            self.assertNotIn("PRIVATE_CUSTOMER_PAYLOAD", output[0])

    def test_operational_awareness_handles_empty_store_without_provider(self):
        with tempfile.TemporaryDirectory() as root:
            output = []
            code = run_cli(
                ["awareness"],
                config_loader=lambda: {"workspace": root},
                provider_factory=lambda _config: self.fail("awareness must not initialize provider"),
                output_fn=output.append,
            )
            self.assertEqual(code, 0)
            report = json.loads(output[0])
            self.assertEqual(report["snapshot"]["uncertainty"], "unknown")
            self.assertEqual(report["attention_items"], [])

    def test_operational_awareness_rejects_out_of_range_limit(self):
        output = []
        code = run_cli(
            ["awareness", "--limit", "101"],
            config_loader=lambda: self.fail("invalid limit must be rejected before config access"),
            output_fn=output.append,
        )
        self.assertEqual(code, 4)
        self.assertIn("ValueError", output[0])

    def test_operational_awareness_command_is_exposed_in_parser(self):
        args = build_parser().parse_args(["awareness", "--goal", "Ship safely", "--limit", "25"])
        self.assertEqual(args.command, "awareness")
        self.assertEqual(args.goal, "Ship safely")
        self.assertEqual(args.limit, 25)


    def test_brain_plan_uses_composed_runtime_without_running_workers(self):
        from types import SimpleNamespace
        runtime = SimpleNamespace(
            brain=SimpleNamespace(create_plan=lambda goal: SimpleNamespace(
                plan_id="plan-1", status="planned", subtasks=("a", "b"))),
            close=lambda: setattr(runtime, "closed", True),
            closed=False,
        )
        output = []
        with patch(
            "core.local_brain_application_runtime.build_local_brain_application_runtime",
            return_value=runtime,
        ):
            code = run_cli(["brain", "plan", "research the topic"],
                           config_loader=lambda: {"workspace": "."},
                           output_fn=output.append)
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertEqual(report["plan_id"], "plan-1")
        self.assertFalse(report["execution_started"])
        self.assertTrue(report["approval_required_before_execution"])
        self.assertTrue(runtime.closed)

    def test_brain_plan_passes_explicit_idempotency_key(self):
        from types import SimpleNamespace
        brain = SimpleNamespace(create_plan=Mock(return_value=SimpleNamespace(
            plan_id="plan-retry-safe", status="planned", subtasks=("task",),
        )))
        runtime = SimpleNamespace(brain=brain, close=Mock())
        output = []
        with patch(
            "core.local_brain_application_runtime.build_local_brain_application_runtime",
            return_value=runtime,
        ):
            code = run_cli(
                ["brain", "plan", "research the topic", "--request-id", "request-123"],
                config_loader=lambda: {"workspace": "."},
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        brain.create_plan.assert_called_once_with(
            "research the topic", idempotency_key="request-123",
        )
        self.assertEqual(json.loads(output[0])["plan_id"], "plan-retry-safe")
        runtime.close.assert_called_once_with()

    def test_brain_plan_parser_accepts_optional_request_id(self):
        parsed = build_parser().parse_args([
            "brain", "plan", "research the topic", "--request-id", "request-123",
        ])
        self.assertEqual(parsed.request_id, "request-123")
        without_key = build_parser().parse_args(["brain", "plan", "research the topic"])
        self.assertIsNone(without_key.request_id)

    def test_brain_tasks_list_is_bounded_and_uses_operator_identity(self):
        from types import SimpleNamespace
        calls = []
        runtime = SimpleNamespace(
            workers=SimpleNamespace(
                operator_actor_id="local-operator",
                runtime=SimpleNamespace(list_task_summaries=lambda **kwargs: (
                    calls.append(kwargs) or [{"task_id": "task-1", "state": "pending"}]
                )),
            ),
            close=lambda: None,
        )
        output = []
        with patch(
            "core.local_brain_application_runtime.build_local_brain_application_runtime",
            return_value=runtime,
        ):
            code = run_cli(["brain", "tasks", "list", "--limit", "7"],
                           config_loader=lambda: {"workspace": "."},
                           output_fn=output.append)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [{"actor_id": "local-operator", "limit": 7}])
        self.assertEqual(json.loads(output[0])["count"], 1)

    def test_brain_task_list_rejects_out_of_range_limit_before_runtime_start(self):
        with patch(
            "core.local_brain_application_runtime.build_local_brain_application_runtime"
        ) as build_runtime:
            code = run_cli(["brain", "tasks", "list", "--limit", "101"],
                           config_loader=lambda: {"workspace": "."},
                           output_fn=lambda _message: None)
        self.assertEqual(code, 4)
        build_runtime.assert_not_called()

    def test_brain_evolve_creates_approval_bound_proposal_without_dispatch(self):
        from types import SimpleNamespace
        planned = SimpleNamespace(
            plan=SimpleNamespace(plan_id="evolution-plan-1"),
            objective_digest="digest-1",
            approval_required=True,
            dispatch_started=False,
        )
        runtime = SimpleNamespace(
            workers=SimpleNamespace(coordinator=object(), operator_actor_id="alice"),
            close=Mock(),
        )
        output = []
        with patch(
            "core.local_brain_application_runtime.build_local_brain_application_runtime",
            return_value=runtime,
        ), patch("automation.evolution_planner.EvolutionPlanner") as planner_type:
            planner_type.return_value.plan.return_value = planned
            code = run_cli(
                ["brain", "evolve", "Improve test reliability", "--request-id", "reliability-1"],
                config_loader=lambda: {"workspace": "."},
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertEqual(report["plan_id"], "evolution-plan-1")
        self.assertTrue(report["approval_required"])
        self.assertFalse(report["dispatch_started"])
        self.assertFalse(report["execution_started"])
        planner_type.return_value.plan.assert_called_once()
        proposal = planner_type.return_value.plan.call_args.kwargs["proposal"]
        self.assertEqual(proposal.objective, "Improve test reliability")
        self.assertEqual(proposal.request_id, "reliability-1")
        self.assertTrue(proposal.subtasks[0].requires_approval)
        runtime.close.assert_called_once_with()

    def test_brain_evolve_parser_accepts_optional_request_id(self):
        parsed = build_parser().parse_args([
            "brain", "evolve", "Improve test reliability", "--request-id", "reliability-1",
        ])
        self.assertEqual(parsed.brain_command, "evolve")
        self.assertEqual(parsed.request_id, "reliability-1")
        without_key = build_parser().parse_args(["brain", "evolve", "Improve test reliability"])
        self.assertIsNone(without_key.request_id)

    def test_brain_parser_exposes_plan_status_and_task_list(self):
        parser = build_parser()
        self.assertEqual(parser.parse_args(["brain", "plan", "do research"]).brain_command, "plan")
        self.assertEqual(parser.parse_args(["brain", "status", "plan-1"]).brain_command, "status")
        parsed = parser.parse_args(["brain", "tasks", "list", "--limit", "12"])
        self.assertEqual(parsed.brain_task_command, "list")
        self.assertEqual(parsed.limit, 12)


    def test_auth_cli_exposes_shared_desktop_session_commands(self):
        parser = build_parser()
        for command in ("login", "logout", "status"):
            args = parser.parse_args(["auth", command])
            self.assertEqual(args.command, "auth")
            self.assertEqual(args.auth_command, command)

    def test_auth_login_uses_shared_session_manager_without_printing_token(self):
        from types import SimpleNamespace

        class Sessions:
            def __init__(self):
                self.credentials = None

            def login(self, username, password):
                self.credentials = (username, password)
                return SimpleNamespace(actor_id="authenticated-owner", session_id="secret-token")

        sessions = Sessions()
        output = []
        with patch("yuki_cli._build_cli_desktop_session_manager", return_value=sessions):
            code = run_cli(
                ["auth", "login"],
                input_fn=lambda _prompt: "alice",
                password_input=lambda _prompt: "Strong password 123!",
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        self.assertEqual(sessions.credentials, ("alice", "Strong password 123!"))
        payload = json.loads(output[0])
        self.assertTrue(payload["authenticated"])
        self.assertEqual(payload["owner_id"], "authenticated-owner")
        self.assertFalse(payload["session_token_exposed"])
        self.assertNotIn("secret-token", output[0])

    def test_auth_status_and_logout_use_current_shared_identity(self):
        from types import SimpleNamespace

        class Sessions:
            def __init__(self):
                self.revoked = None

            def current_identity(self):
                return SimpleNamespace(actor_id="authenticated-owner", session_id="secret-token")

            def logout(self, *, expected_identity):
                self.revoked = expected_identity.session_id
                return True

        sessions = Sessions()
        with patch("yuki_cli._build_cli_desktop_session_manager", return_value=sessions):
            status_output = []
            status_code = run_cli(["auth", "status"], output_fn=status_output.append)
            logout_output = []
            logout_code = run_cli(["auth", "logout"], output_fn=logout_output.append)
        self.assertEqual(status_code, 0)
        self.assertTrue(json.loads(status_output[0])["authenticated"])
        self.assertNotIn("secret-token", status_output[0])
        self.assertEqual(logout_code, 0)
        self.assertEqual(sessions.revoked, "secret-token")
        self.assertTrue(json.loads(logout_output[0])["session_revoked"])

    def test_external_skill_owner_prefers_authenticated_desktop_identity(self):
        import sys
        from types import ModuleType, SimpleNamespace

        class Sessions:
            def current_identity(self):
                return SimpleNamespace(actor_id="desktop-account-owner")

        with patch.dict(sys.modules, {"keyring": ModuleType("keyring")}):
            with patch("importlib.util.find_spec", return_value=object()):
                with patch("yuki_cli._build_cli_desktop_session_manager", return_value=Sessions()):
                    from yuki_cli import _external_skill_owner
                    self.assertEqual(_external_skill_owner(Path(".")), "desktop-account-owner")


    def test_external_skill_owner_requires_login_when_keyring_is_available(self):
        import sys
        from types import ModuleType

        class Sessions:
            def current_identity(self):
                return None

        with patch.dict(sys.modules, {"keyring": ModuleType("keyring")}):
            with patch("importlib.util.find_spec", return_value=object()):
                with patch("yuki_cli._build_cli_desktop_session_manager", return_value=Sessions()):
                    from yuki_cli import _external_skill_owner
                    with self.assertRaisesRegex(PermissionError, "yuki auth login"):
                        _external_skill_owner(Path("."))


    def test_external_skill_owner_does_not_fallback_when_installed_keyring_backend_fails(self):
        import sys
        from types import ModuleType

        with patch.dict(sys.modules, {"keyring": ModuleType("keyring")}):
            with patch("importlib.util.find_spec", return_value=object()):
                with patch(
                    "yuki_cli._build_cli_desktop_session_manager",
                    side_effect=RuntimeError("credential backend unavailable"),
                ):
                    with patch(
                        "core.local_owner_identity.load_or_create_local_owner_id",
                        return_value="machine-local-owner",
                    ) as local_owner:
                        from yuki_cli import _external_skill_owner
                        with self.assertRaisesRegex(RuntimeError, "credential backend unavailable"):
                            _external_skill_owner(Path("."))
                        local_owner.assert_not_called()

    def test_external_skill_owner_does_not_fallback_when_installed_keyring_import_fails(self):
        import builtins
        import sys
        from types import ModuleType

        real_import = builtins.__import__

        def broken_keyring_import(name, *args, **kwargs):
            if name == "keyring":
                raise ImportError("installed keyring dependency is broken")
            return real_import(name, *args, **kwargs)

        with patch.dict(sys.modules, {"keyring": None}):
            with patch("importlib.util.find_spec", return_value=object()):
                with patch("builtins.__import__", side_effect=broken_keyring_import):
                    with patch(
                        "core.local_owner_identity.load_or_create_local_owner_id",
                        return_value="machine-local-owner",
                    ) as local_owner:
                        from yuki_cli import _external_skill_owner
                        with self.assertRaisesRegex(ImportError, "installed keyring dependency is broken"):
                            _external_skill_owner(Path("."))
                        local_owner.assert_not_called()

    def test_external_skill_owner_uses_local_identity_only_when_keyring_package_is_absent(self):
        import sys

        with patch.dict(sys.modules, {"keyring": None}):
            with patch("importlib.util.find_spec", return_value=None):
                with patch(
                    "core.local_owner_identity.load_or_create_local_owner_id",
                    return_value="machine-local-owner",
                ) as local_owner:
                    from yuki_cli import _external_skill_owner
                    self.assertEqual(
                        _external_skill_owner(Path(".")),
                        "machine-local-owner",
                    )
                    local_owner.assert_called_once_with(Path("."))


    def test_learning_proposal_commands_require_consent_and_do_not_initialize_provider(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            output = []
            code = run_cli(
                ["learning", "proposals", "list"],
                config_loader=lambda: {"workspace": str(workspace)},
                provider_factory=lambda _config: self.fail("provider must not initialize"),
                output_fn=output.append,
            )
            self.assertEqual(code, 3)
            self.assertIn("Enable local learning consent", output[0])

    def test_learning_proposal_cli_generate_list_and_confirmed_dismissal(self):
        from automation.local_worker_runtime import LOCAL_OPERATOR_ACTOR
        from learning.service import OwnerLearningService

        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            service = OwnerLearningService(workspace / "learning")
            service.set_consent(
                LOCAL_OPERATOR_ACTOR, local_learning=True,
                model_training=False, confirm=True,
            )
            for index in range(5):
                service.record_task_outcome(
                    LOCAL_OPERATOR_ACTOR, "failure",
                    source_event_id=f"cli-proposal-{index}",
                )
            config_loader = lambda: {"workspace": str(workspace)}
            provider_factory = lambda _config: self.fail("provider must not initialize")

            output = []
            code = run_cli(
                ["learning", "proposals", "generate"],
                config_loader=config_loader, provider_factory=provider_factory,
                output_fn=output.append,
            )
            self.assertEqual(code, 0)
            generated = json.loads(output[0])
            self.assertEqual(generated["count"], 1)
            self.assertTrue(generated["recommendation_only"])
            self.assertFalse(generated["auto_applied"])
            proposal_id = generated["proposals"][0]["proposal_id"]

            output = []
            code = run_cli(
                ["learning", "proposals", "list"],
                config_loader=config_loader, provider_factory=provider_factory,
                output_fn=output.append,
            )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output[0])["count"], 1)

            output = []
            code = run_cli(
                ["learning", "proposals", "dismiss", proposal_id],
                config_loader=config_loader, provider_factory=provider_factory,
                input_fn=lambda _prompt: "yes", output_fn=output.append,
            )
            self.assertEqual(code, 0)
            dismissed = json.loads(output[0])
            self.assertEqual(dismissed["proposal"]["status"], "dismissed")
            self.assertFalse(dismissed["auto_applied"])

    def test_learning_proposal_cli_parser_is_exposed(self):
        args = build_parser().parse_args([
            "learning", "proposals", "generate",
            "--min-samples", "7", "--failure-threshold", "0.5",
        ])
        self.assertEqual(args.command, "learning")
        self.assertEqual(args.learning_command, "proposals")
        self.assertEqual(args.proposal_command, "generate")
        self.assertEqual(args.min_samples, 7)
        self.assertEqual(args.failure_threshold, 0.5)

    def test_installed_skill_dependency_plan_cli_is_read_only(self):
        from core.skill_packs import install_skill_pack
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_a = root / "root.json"
            source_b = root / "writer.json"
            source_a.write_text(json.dumps({
                "schema_version": 1, "name": "root_helper",
                "description": "Root helper", "instructions": "Use as guidance.",
                "risk": "high", "dependencies": {
                    "skills": [{"id": "writer_helper", "version": ">=1.0"}],
                },
            }), encoding="utf-8")
            source_b.write_text(json.dumps({
                "schema_version": 1, "name": "writer_helper",
                "description": "Writer helper", "instructions": "Use as guidance.",
                "risk": "high",
            }), encoding="utf-8")
            installed = root / "installed"
            install_skill_pack(source_a, installed)
            install_skill_pack(source_b, installed)
            before = {p.name: p.read_bytes() for p in installed.glob("*.json")}
            output = []
            from unittest.mock import patch
            with patch("core.skill_packs.installed_skill_directory", return_value=installed):
                code = run_cli(
                    ["skills", "packs", "dependencies", "root_helper"],
                    config_loader=lambda: self.fail("dependency planning must not load config"),
                    provider_factory=lambda *_args: self.fail("dependency planning must not initialize a provider"),
                    output_fn=output.append,
                )
            self.assertEqual(code, 0)
            report = json.loads(output[0])
            self.assertTrue(report["ready"])
            self.assertEqual(report["installation_order"], ["writer_helper", "root_helper"])
            self.assertFalse(report["package_installation_performed"])
            self.assertEqual(before, {p.name: p.read_bytes() for p in installed.glob("*.json")})

    def test_installed_skill_dependency_plan_cli_parser_is_exposed(self):
        args = build_parser().parse_args([
            "skills", "packs", "dependencies", "root_helper",
        ])
        self.assertEqual(args.skill_command, "packs")
        self.assertEqual(args.pack_command, "dependencies")
        self.assertEqual(args.skill_name, "root_helper")

    def test_intelligence_status_command_is_read_only_and_does_not_initialize_provider(self):
        output = []
        code = run_cli(
            ["intelligence", "status"],
            config_loader=lambda: {"provider": "ollama"},
            provider_factory=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("intelligence status must not initialize a provider")
            ),
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(output), 1)
        report = json.loads(output[0])
        self.assertTrue(report["read_only"])
        self.assertFalse(report["network_requests_performed"])
        self.assertFalse(report["tool_execution_enabled"])
        self.assertFalse(report["agi_claim"])
        self.assertFalse(report["asi_claim"])
        self.assertEqual(report["agi_assessment"]["status"], "not_assessed")

    def test_intelligence_benchmarks_command_does_not_load_config_or_provider(self):
        output = []
        code = run_cli(
            ["intelligence", "benchmarks"],
            config_loader=lambda: (_ for _ in ()).throw(
                AssertionError("benchmark catalog must not load configuration")
            ),
            provider_factory=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("benchmark catalog must not initialize a provider")
            ),
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(output), 1)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "measurement_plan_only")
        self.assertEqual(report["overall_intelligence_level"], "not_assessed")
        self.assertFalse(report["agi_claim"])
        self.assertFalse(report["asi_claim"])
        self.assertTrue(all(item["score"] is None for item in report["dimensions"]))

    def test_intelligence_commands_are_exposed_in_cli_parser(self):
        status = build_parser().parse_args(["intelligence", "status"])
        benchmarks = build_parser().parse_args(["intelligence", "benchmarks"])
        self.assertEqual(status.intelligence_command, "status")
        self.assertEqual(benchmarks.intelligence_command, "benchmarks")


if __name__ == "__main__":
    unittest.main()
