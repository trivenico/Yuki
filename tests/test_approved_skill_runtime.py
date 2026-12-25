"""Tests for the approved-skill runtime facade."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from core.approved_skill_runtime import ApprovedSkillRuntime
from core.approved_skill_wiring import SkillApprovalStore


class DemoSkill:
    name = "weather"
    risk = "low"
    requires_approval = False
    def execute(self, argument=""):
        return type("Result", (), {"ok": True, "message": "done:" + argument})()


class Registry:
    def __init__(self):
        self.items = {}
    def register(self, skill):
        if skill.name in self.items:
            raise ValueError("duplicate")
        self.items[skill.name] = skill
    def get(self, name):
        return self.items.get(name)


class ApprovedSkillRuntimeTests(unittest.TestCase):
    def test_bounded_result_data_respects_serialized_json_budget(self):
        from core.guarded_skill_runtime import _bounded_result_data

        cases = [
            ({"text": "x" * 10_000}, 64),
            ({"text": "\\n\\t\\x00" * 100}, 80),
            ({"nested": [{"value": "😀" * 100}, {"value": 42}]}, 48),
            ({"a": True, "b": [1, 2, 3]}, 32),
        ]
        for value, limit in cases:
            with self.subTest(limit=limit, value_type=type(value).__name__):
                bounded, truncated = _bounded_result_data(value, limit)
                self.assertIsNotNone(bounded)
                self.assertLessEqual(
                    len(json.dumps(bounded, ensure_ascii=True, separators=(",", ":"))),
                    limit,
                )
                if len(json.dumps(value, ensure_ascii=True, separators=(",", ":"))) > limit:
                    self.assertTrue(truncated)

    def test_bounded_result_data_rejects_non_finite_and_unsupported_values(self):
        from core.guarded_skill_runtime import _bounded_result_data

        for value in ({"number": float("nan")}, {"object": object()}, {1: "non-string-key"}):
            with self.subTest(value=type(value).__name__):
                bounded, truncated = _bounded_result_data(value, 128)
                self.assertIsNone(bounded)
                self.assertTrue(truncated)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "weather.skill.json").write_text(json.dumps({
            "name": "weather", "description": "Weather lookup",
            "risk": "low", "permissions": ["network"], "entrypoint": "weather.py",
        }), encoding="utf-8")
        self.registry = Registry()
        self.store = SkillApprovalStore(self.root / "approvals.db")
        self.events = []
        self.runtime = ApprovedSkillRuntime(self.registry, self.store, audit=lambda a, s: self.events.append((a, s)))
        self.candidate = self.runtime.discover(self.root)[0]

    def test_manages_exempts_only_explicit_trusted_builtins(self):
        runtime = ApprovedSkillRuntime(
            self.registry, self.store, trusted_builtin_names={"builtin"},
        )
        self.registry.register(DemoSkill())
        self.assertTrue(runtime.manages("weather"))
        self.assertFalse(runtime.manages("builtin"))
        self.assertFalse(runtime.manages("missing"))

    def test_builtin_name_does_not_exempt_replacement_instance(self):
        original = DemoSkill()
        self.registry.register(original)
        self.registry.trusted_builtin_instances = {"weather": original}
        runtime = ApprovedSkillRuntime(
            self.registry, self.store, trusted_builtin_names={"weather"},
        )
        self.assertFalse(runtime.manages("weather"))
        self.registry.items["weather"] = DemoSkill()
        self.assertTrue(runtime.manages("weather"))

    def test_only_approved_matching_risk_instance_is_wired(self):
        self.assertEqual(self.runtime.wire_approved((self.candidate,), {"weather": DemoSkill()}), ())
        self.store.approve(self.candidate, approved_by="operator")
        self.assertEqual(self.runtime.wire_approved((self.candidate,), {"weather": DemoSkill()}), ("weather",))

    def test_invocation_routes_through_guarded_runtime(self):
        self.store.approve(self.candidate, approved_by="operator")
        self.runtime.wire_approved((self.candidate,), {"weather": DemoSkill()})
        blocked = self.runtime.invoke("weather", "sunny")
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.status, "approval_required")
        self.runtime.approve_invocation("weather", "sunny")
        result = self.runtime.invoke("weather", "sunny")
        self.assertTrue(result.ok)
        self.assertEqual(result.message, "done:sunny")
        self.assertEqual(self.events[-1], ("skill:invoke", "completed"))

    def test_unknown_skill_cannot_be_approved_or_invoked(self):
        with self.assertRaises(ValueError):
            self.runtime.approve_invocation("not-registered")
        result = self.runtime.invoke("not-registered")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "not_found")

    def test_unknown_risk_registration_requires_persistent_review(self):
        class UnknownRisk:
            name = "weather"
            risk = "custom-unreviewed-risk"
            requires_approval = False
            def execute(self, argument=""):
                return type("Result", (), {"ok": True, "message": "executed"})()
        self.registry.register(UnknownRisk())
        first = self.runtime.invoke("weather")
        self.assertEqual(first.status, "persistent_approval_required")
        with self.assertRaises(ValueError):
            self.runtime.approve_invocation("weather")

    def test_high_risk_manual_registration_requires_persistent_review(self):
        class HighRisk:
            name = "weather"
            risk = "high"
            requires_approval = True
            def execute(self, argument=""):
                return type("Result", (), {"ok": True, "message": "executed"})()
        # Register through the test registry to isolate invocation policy.
        self.registry.register(HighRisk())
        first = self.runtime.invoke("weather")
        self.assertEqual(first.status, "persistent_approval_required")
        with self.assertRaises(ValueError):
            self.runtime.approve_invocation("weather")



    def test_invalid_invocation_approval_arguments_are_rejected(self):
        with self.assertRaises(ValueError):
            self.runtime.approve_invocation([], "")
        with self.assertRaises(ValueError):
            self.runtime.approve_invocation("weather", chr(0xD800))

    def test_unreviewed_registered_skill_is_blocked_before_invocation_approval(self):
        self.registry.register(DemoSkill())
        with self.assertRaisesRegex(ValueError, "persistent skill review"):
            self.runtime.approve_invocation("weather")
        result = self.runtime.invoke("weather")
        self.assertEqual(result.status, "persistent_approval_required")

    def test_revoked_persistent_review_blocks_and_burns_one_shot_approval(self):
        skill = DemoSkill()
        self.store.approve(self.candidate, approved_by="operator")
        self.runtime.wire_approved((self.candidate,), {"weather": skill})
        self.runtime.approve_invocation("weather", "sunny")
        self.assertTrue(self.store.revoke(self.candidate.name, self.candidate.content_sha256))
        result = self.runtime.invoke("weather", "sunny")
        self.assertEqual(result.status, "persistent_approval_required")
        self.assertFalse(self.runtime.invocation_approvals.consume("weather", "sunny"))

    def test_manifest_change_after_wiring_blocks_invocation(self):
        skill = DemoSkill()
        self.store.approve(self.candidate, approved_by="operator")
        self.runtime.wire_approved((self.candidate,), {"weather": skill})
        self.runtime.approve_invocation("weather", "sunny")
        manifest = self.root / "weather.skill.json"
        manifest.write_text(manifest.read_text(encoding="utf-8") + " ", encoding="utf-8")
        result = self.runtime.invoke("weather", "sunny")
        self.assertEqual(result.status, "persistent_approval_required")

    def test_registry_replacement_after_wiring_blocks_invocation(self):
        original = DemoSkill()
        replacement = DemoSkill()
        self.store.approve(self.candidate, approved_by="operator")
        self.runtime.wire_approved((self.candidate,), {"weather": original})
        self.runtime.approve_invocation("weather", "sunny")
        self.registry.items["weather"] = replacement
        result = self.runtime.invoke("weather", "sunny")
        self.assertEqual(result.status, "persistent_approval_required")
        self.assertFalse(self.runtime.invocation_approvals.consume("weather", "sunny"))

    def test_structured_result_data_is_bounded(self):
        from core.guarded_skill_runtime import OneShotSkillApprovals, invoke_registered_skill

        class LargeResultSkill:
            name = "large"
            risk = "low"
            requires_approval = False
            def execute(self, _argument=""):
                return {"ok": True, "message": "done", "payload": "x" * 100_000}

        registry = Registry()
        registry.register(LargeResultSkill())
        events = []
        result = invoke_registered_skill(
            registry, "large", approvals=OneShotSkillApprovals(),
            audit=lambda action, status: events.append((action, status)),
            max_result_chars=64,
        )
        self.assertTrue(result.ok)
        self.assertLessEqual(len(result.data["payload"]), 64)
        self.assertIn(("skill:invoke", "result_data_truncated"), events)

    def test_required_audit_failure_blocks_skill_before_execution(self):
        skill = DemoSkill()
        executed = []
        skill.execute = lambda argument="": executed.append(argument) or "should not run"
        self.store.approve(self.candidate, approved_by="operator")
        runtime = ApprovedSkillRuntime(
            self.registry, self.store, audit=lambda _action, _status: False,
            require_audit=True,
        )
        runtime.discover(self.root)
        runtime.wire_approved((self.candidate,), {"weather": skill})
        runtime.approve_invocation("weather", "sensitive-action")
        result = runtime.invoke("weather", "sensitive-action")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "audit_unavailable")
        self.assertEqual(executed, [])

    def test_required_audit_needs_positive_durable_receipt(self):
        skill = DemoSkill()
        self.store.approve(self.candidate, approved_by="operator")
        events = []
        runtime = ApprovedSkillRuntime(
            self.registry, self.store,
            audit=lambda action, status: events.append((action, status)) or True,
            require_audit=True,
        )
        runtime.discover(self.root)
        runtime.wire_approved((self.candidate,), {"weather": skill})
        runtime.approve_invocation("weather", "approved")
        result = runtime.invoke("weather", "approved")
        self.assertTrue(result.ok)
        self.assertEqual(events[0], ("skill:invoke", "execution_started"))

    def test_final_audit_failure_reports_unknown_outcome_after_execution(self):
        skill = DemoSkill()
        executed = []
        skill.execute = lambda argument="": executed.append(argument) or "done"
        self.store.approve(self.candidate, approved_by="operator")
        events = []
        def audit(action, status):
            events.append((action, status))
            return status == "execution_started"
        runtime = ApprovedSkillRuntime(
            self.registry, self.store, audit=audit, require_audit=True,
        )
        runtime.discover(self.root)
        runtime.wire_approved((self.candidate,), {"weather": skill})
        runtime.approve_invocation("weather", "perform-side-effect")
        result = runtime.invoke("weather", "perform-side-effect")
        self.assertEqual(executed, ["perform-side-effect"])
        self.assertEqual(result.status, "audit_outcome_unknown")
        self.assertIn("inspect side effects before retrying", result.message)
        self.assertEqual(events, [
            ("skill:invoke", "execution_started"),
            ("skill:invoke", "completed"),
        ])

    def test_non_json_result_data_is_not_returned(self):
        from core.guarded_skill_runtime import OneShotSkillApprovals, invoke_registered_skill

        class InvalidDataSkill:
            name = "invalid-data"
            risk = "low"
            requires_approval = False
            def execute(self, _argument=""):
                return {"ok": True, "message": "done", "payload": object()}

        registry = Registry()
        registry.register(InvalidDataSkill())
        result = invoke_registered_skill(
            registry, "invalid-data", approvals=OneShotSkillApprovals(),
        )
        self.assertTrue(result.ok)
        self.assertIsNone(result.data)


    def test_approval_is_bound_to_exact_argument(self):
        class HighRisk:
            name = "weather"
            risk = "high"
            requires_approval = True
            def execute(self, argument=""):
                return type("Result", (), {"ok": True, "message": "executed:" + argument})()
        reviewed = HighRisk()
        reviewed.risk = "low"
        self.store.approve(self.candidate, approved_by="operator")
        self.assertEqual(self.runtime.wire_approved((self.candidate,), {"weather": reviewed}), ("weather",))
        self.runtime.approve_invocation("weather", "approved-input")
        changed = self.runtime.invoke("weather", "changed-input")
        self.assertEqual(changed.status, "approval_required")
        exact = self.runtime.invoke("weather", "approved-input")
        self.assertTrue(exact.ok)
        self.assertEqual(exact.message, "executed:approved-input")
        replay = self.runtime.invoke("weather", "approved-input")
        self.assertEqual(replay.status, "approval_required")

    def test_one_shot_approval_consumption_is_atomic_for_exact_argument(self):
        import threading
        from core.guarded_skill_runtime import OneShotSkillApprovals

        approvals = OneShotSkillApprovals()
        approvals.approve("weather", "same-input")
        barrier = threading.Barrier(3)
        outcomes = []
        lock = threading.Lock()

        def consume():
            barrier.wait()
            outcome = approvals.consume("weather", "same-input")
            with lock:
                outcomes.append(outcome)

        threads = [threading.Thread(target=consume) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(timeout=5)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(outcomes.count(True), 1)
        self.assertEqual(outcomes.count(False), 1)

    def test_invalid_utf8_argument_is_rejected_without_exception(self):
        self.registry.register(DemoSkill())
        result = self.runtime.invoke("weather", chr(0xD800))
        self.assertEqual(result.status, "invalid_argument")
        self.assertFalse(result.ok)


    def test_runtime_rejects_skill_identity_change_after_approval(self):
        from core.guarded_skill_runtime import OneShotSkillApprovals, invoke_registered_skill

        approved_skill = DemoSkill()
        replacement_skill = DemoSkill()

        class MutableRegistry:
            def get(self, name):
                return replacement_skill

        approvals = OneShotSkillApprovals()
        approvals.approve("weather", "safe-input")
        result = invoke_registered_skill(
            MutableRegistry(),
            "weather",
            "safe-input",
            approvals=approvals,
            expected_skill=approved_skill,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "skill_identity_changed")
        self.assertEqual(approvals.consume("weather", "safe-input"), False)


    def test_multiple_discovery_roots_keep_independent_approved_skills(self):
        other_root = self.root / "additional"
        other_root.mkdir()
        (other_root / "forecast.skill.json").write_text(json.dumps({
            "name": "forecast", "description": "Forecast lookup",
            "risk": "low", "permissions": [], "entrypoint": "forecast.py",
        }), encoding="utf-8")

        class ForecastSkill:
            name = "forecast"
            risk = "low"
            requires_approval = False

            def execute(self, argument=""):
                return type("Result", (), {"ok": True, "message": "forecast:" + argument})()

        weather = DemoSkill()
        forecast = ForecastSkill()
        self.store.approve(self.candidate, approved_by="operator")
        self.assertEqual(
            self.runtime.wire_approved((self.candidate,), {"weather": weather}),
            ("weather",),
        )

        forecast_candidate = self.runtime.discover(other_root)[0]
        # Discovering a second root must not invalidate the first root's binding.
        self.runtime.approve_invocation("weather", "sunny")
        weather_result = self.runtime.invoke("weather", "sunny")
        self.assertTrue(weather_result.ok)
        self.assertEqual(weather_result.message, "done:sunny")

        self.store.approve(forecast_candidate, approved_by="operator")
        self.assertEqual(
            self.runtime.wire_approved((forecast_candidate,), {"forecast": forecast}),
            ("forecast",),
        )

        # Refreshing one root must not discard the other root's trusted binding.
        self.assertEqual(self.runtime.discover(self.root), (self.candidate,))
        self.runtime.approve_invocation("forecast", "tomorrow")
        result = self.runtime.invoke("forecast", "tomorrow")
        self.assertTrue(result.ok)
        self.assertEqual(result.message, "forecast:tomorrow")

    def test_identical_candidate_from_two_roots_is_rejected_as_ambiguous(self):
        other_root = self.root / "duplicate"
        other_root.mkdir()
        source = self.root / "weather.skill.json"
        (other_root / "weather.skill.json").write_bytes(source.read_bytes())

        duplicate_candidate = self.runtime.discover(other_root)[0]
        self.assertEqual(duplicate_candidate, self.candidate)
        self.store.approve(self.candidate, approved_by="operator")
        # Equal frozen candidate values still belong to two distinct roots.
        self.assertEqual(
            self.runtime.wire_approved((duplicate_candidate,), {"weather": DemoSkill()}),
            (),
        )
        self.assertIsNone(self.registry.get("weather"))





    def test_trusted_builtin_snapshot_accepts_read_only_registry_mapping(self):
        from types import MappingProxyType

        skill = DemoSkill()
        registry = Registry()
        registry.register(skill)
        registry.trusted_builtin_instances = MappingProxyType({"weather": skill})
        runtime = ApprovedSkillRuntime(
            registry, self.store, trusted_builtin_names={"weather"},
        )
        self.assertIs(runtime.trusted_builtin_instances["weather"], skill)
        self.assertFalse(runtime.manages("weather"))

    def test_trusted_builtin_identity_snapshot_is_immutable(self):
        skill = DemoSkill()
        registry = Registry()
        registry.register(skill)
        registry.trusted_builtin_instances = {"weather": skill}
        runtime = ApprovedSkillRuntime(
            registry, self.store, trusted_builtin_names={"weather"},
        )
        with self.assertRaises(TypeError):
            runtime.trusted_builtin_instances["weather"] = DemoSkill()
        registry.trusted_builtin_instances["weather"] = DemoSkill()
        self.assertIs(runtime.trusted_builtin_instances["weather"], skill)

    def test_trusted_builtin_low_risk_runs_without_one_shot_approval(self):
        class LowRiskSkill:
            name = "builtin_weather"
            risk = "low"
            requires_approval = False

            def execute(self, argument=""):
                return "forecast:" + argument

        skill = LowRiskSkill()
        registry = Registry()
        registry.register(skill)
        registry.trusted_builtin_instances = {"builtin_weather": skill}
        runtime = ApprovedSkillRuntime(
            registry, self.store,
            trusted_builtin_names={"builtin_weather"},
        )
        result = runtime.invoke("builtin_weather", "tomorrow")
        self.assertTrue(result.ok)
        self.assertEqual(result.message, "forecast:tomorrow")

    def test_trusted_builtin_high_risk_requires_fresh_one_shot_approval(self):
        class HighRiskSkill:
            name = "builtin_admin"
            risk = "high"
            requires_approval = True

            def execute(self, argument=""):
                return "completed:" + argument

        skill = HighRiskSkill()
        registry = Registry()
        registry.register(skill)
        registry.trusted_builtin_instances = {"builtin_admin": skill}
        runtime = ApprovedSkillRuntime(
            registry, self.store,
            trusted_builtin_names={"builtin_admin"},
        )
        self.assertEqual(runtime.invoke("builtin_admin", "rotate").status, "approval_required")
        runtime.approve_invocation("builtin_admin", "rotate")
        self.assertTrue(runtime.invoke("builtin_admin", "rotate").ok)
        self.assertEqual(runtime.invoke("builtin_admin", "rotate").status, "approval_required")

    def test_trusted_builtin_replacement_does_not_inherit_builtin_trust(self):
        class LowRiskSkill:
            name = "builtin_weather"
            risk = "low"
            requires_approval = False
            def execute(self, argument=""):
                return "ok"

        original = LowRiskSkill()
        replacement = LowRiskSkill()
        registry = Registry()
        registry.register(original)
        registry.trusted_builtin_instances = {"builtin_weather": original}
        runtime = ApprovedSkillRuntime(
            registry, self.store, trusted_builtin_names={"builtin_weather"},
        )
        registry.items["builtin_weather"] = replacement
        result = runtime.invoke("builtin_weather", "today")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "persistent_approval_required")


if __name__ == "__main__":
    unittest.main()
