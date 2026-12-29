import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ui.desktop.authenticated_skill_catalog import AuthenticatedDesktopSkillCatalog


class FakeSessions:
    def __init__(self, identity):
        self.identity = identity

    def current_identity(self):
        return self.identity


class FakeCatalog:
    def __init__(self, directory, *, owner_id):
        self.directory = directory
        self.owner_id = owner_id
        self.calls = []

    def stage(self, source, **kwargs):
        self.calls.append(("stage", source, kwargs))
        return {"skill_id": kwargs["skill_id"], "instructions": "untrusted payload", "trust_state": "quarantined"}

    def stage(self, source, **kwargs):
        self.calls.append(("stage", source, kwargs, Path(source).read_bytes()))
        return {"skill_id": kwargs["skill_id"], "trust_state": "quarantined", "instructions": "untrusted"}

    def list(self, **kwargs):
        self.calls.append(("list", kwargs))
        return [{
            "skill_id": "example.skill", "trust_state": "quarantined",
            "instructions": "untrusted payload",
        }]

    def get(self, skill_id):
        self.calls.append(("get", skill_id))
        return {"skill_id": skill_id, "instructions": "untrusted payload"}

    def review(self, skill_id, **kwargs):
        self.calls.append(("review", skill_id, kwargs))
        return {"skill_id": skill_id, "review": {"reviewer": kwargs["reviewer"]}}

    def update(self, source_file, **kwargs):
        self.calls.append(("update", source_file, kwargs, Path(source_file).read_bytes()))
        return {"skill_id": kwargs["skill_id"], "trust_state": "quarantined", "instructions": "updated untrusted"}
    def remove(self, skill_id, **kwargs):
        self.calls.append(("remove", skill_id, kwargs))
        return {"skill_id": skill_id, "trust_state": "removed", "instructions": ""}
    def enable(self, skill_id, **kwargs):
        self.calls.append(("enable", skill_id, kwargs))
        return {"skill_id": skill_id, "trust_state": "enabled"}

    def disable(self, skill_id, **kwargs):
        self.calls.append(("disable", skill_id, kwargs))
        return {"skill_id": skill_id, "trust_state": "disabled"}

    def revoke(self, skill_id, **kwargs):
        self.calls.append(("revoke", skill_id, kwargs))
        return {"skill_id": skill_id, "trust_state": "revoked"}


class AuthenticatedDesktopSkillCatalogTests(unittest.TestCase):
    def setUp(self):
        self.identity = SimpleNamespace(actor_id="authenticated-desktop-owner", session_id="session-1")
        self.sessions = FakeSessions(self.identity)
        self.created = []

        def factory(directory, *, owner_id):
            catalog = FakeCatalog(directory, owner_id=owner_id)
            self.created.append(catalog)
            return catalog

        self.facade = AuthenticatedDesktopSkillCatalog(
            identity=self.identity, sessions=self.sessions, catalog_factory=factory,
        )

    def test_catalog_namespace_comes_from_authenticated_actor_not_request_input(self):
        self.assertEqual(self.created[0].owner_id, self.identity.actor_id)
        self.assertNotIn("owner_id", self.facade.list()[0])

    def test_stage_pinned_verifies_before_quarantine_and_redacts_result(self):
        verified = {
            "repository": "example/skills", "path": "skills/SKILL.md",
            "commit": "d" * 40, "blob_sha": "e" * 40,
        }
        with patch(
            "ui.desktop.authenticated_skill_catalog.fetch_pinned_skill",
            return_value=(verified, b"# New skill\\n"),
        ) as fetch:
            result = self.facade.stage_pinned(
                skill_id="example.skill", repository="example/skills",
                source_path="skills/SKILL.md", commit="d" * 40,
            )
        fetch.assert_called_once_with("example", "skills", "d" * 40, "skills/SKILL.md")
        stage_call = next(call for call in self.created[0].calls if call[0] == "stage")
        self.assertEqual(stage_call[2]["actor"], self.identity.actor_id)
        self.assertEqual(stage_call[2]["commit"], verified["commit"])
        self.assertEqual(stage_call[3], b"# New skill\\n")
        self.assertNotIn("instructions", result)
        self.assertFalse(Path(stage_call[1]).exists())

    def test_pinned_stage_revalidates_session_after_fetch(self):
        verified = {
            "repository": "example/skills", "path": "skills/SKILL.md",
            "commit": "d" * 40, "blob_sha": "e" * 40,
        }
        def expire_session(*args):
            self.sessions.identity = SimpleNamespace(
                actor_id="different-owner", session_id="session-2",
            )
            return verified, b"# New skill"
        with patch(
            "ui.desktop.authenticated_skill_catalog.fetch_pinned_skill",
            side_effect=expire_session,
        ):
            with self.assertRaises(PermissionError):
                self.facade.stage_pinned(
                    skill_id="example.skill", repository="example/skills",
                    source_path="skills/SKILL.md", commit="d" * 40,
                )
        self.assertEqual(self.created[0].calls, [])

    def test_list_never_returns_untrusted_instruction_text(self):
        records = self.facade.list()
        self.assertEqual(len(records), 1)
        self.assertNotIn("instructions", records[0])
        self.assertEqual(records[0]["skill_id"], "example.skill")

    def test_inspect_and_compatibility_are_session_bound_and_do_not_expose_instructions(self):
        self.created[0].get = lambda skill_id: {
            "skill_id": skill_id,
            "instructions": "untrusted prompt content",
            "trust_state": "quarantined",
            "source": {
                "repository": "example/skills",
                "path": "skills/example/SKILL.md",
                "commit": "a" * 40,
                "content_sha256": "b" * 64,
            },
            "upstream_metadata": {},
        }
        inspected = self.facade.inspect("example.skill")
        self.assertEqual(inspected["skill_id"], "example.skill")
        self.assertNotIn("instructions", inspected)
        report = self.facade.compatibility("example.skill")
        self.assertEqual(report["skill_id"], "example.skill")
        self.assertEqual(report["trust_state"], "quarantined")
        self.assertEqual(report["source"]["commit"], "a" * 40)
        self.assertFalse(report["execution_enabled"])
        self.assertFalse(report["execution_performed"])
        self.assertNotIn("untrusted prompt content", repr(report))

    def test_stage_and_get_never_return_untrusted_instruction_text(self):
        with tempfile.TemporaryDirectory(prefix="yuki-skill-test-") as temporary:
            source = Path(temporary) / "SKILL.md"
            source.write_text("# Example skill\\n", encoding="utf-8")
            staged = self.facade.stage(
                str(source), skill_id="example.skill", repository="example/skills",
                source_path="skills/SKILL.md", commit="a" * 40,
            )
        fetched = self.facade.get("example.skill")
        self.assertNotIn("instructions", staged)
        self.assertNotIn("instructions", fetched)
        self.assertEqual(staged["trust_state"], "quarantined")

    def test_review_and_lifecycle_actor_are_bound_to_authenticated_identity(self):
        self.facade.review(
            "example.skill", security_reviewed=True, license_reviewed=True,
            note="Reviewed source and license.", confirm=True,
        )
        self.facade.enable("example.skill", confirm=True)
        self.facade.disable("example.skill", confirm=True)
        self.facade.revoke("example.skill", confirm=True)
        review_call = next(call for call in self.created[0].calls if call[0] == "review")
        self.assertEqual(review_call[2]["reviewer"], self.identity.actor_id)
        for call in self.created[0].calls:
            if call[0] in {"enable", "disable", "revoke"}:
                self.assertEqual(call[2]["actor"], self.identity.actor_id)


    def test_update_and_remove_use_the_authenticated_actor_and_hide_instructions(self):
        verified = {
            "repository": "example/skills", "path": "skills/SKILL.md",
            "commit": "b" * 40, "blob_sha": "c" * 40,
        }
        with patch(
            "ui.desktop.authenticated_skill_catalog.fetch_pinned_skill",
            return_value=(verified, b"# Verified skill\\n"),
        ) as fetch:
            updated = self.facade.update(
                skill_id="example.skill", repository="example/skills",
                source_path="skills/SKILL.md", commit="b" * 40, confirm=True,
            )
        fetch.assert_called_once_with("example", "skills", "b" * 40, "skills/SKILL.md")
        removed = self.facade.remove("example.skill", confirm=True)
        self.assertNotIn("instructions", updated)
        self.assertNotIn("instructions", removed)
        update_call = next(call for call in self.created[0].calls if call[0] == "update")
        remove_call = next(call for call in self.created[0].calls if call[0] == "remove")
        self.assertEqual(update_call[2]["confirm"], True)
        self.assertEqual(update_call[2]["repository"], verified["repository"])
        self.assertEqual(update_call[2]["commit"], verified["commit"])
        self.assertEqual(update_call[3], b"# Verified skill\\n")
        self.assertFalse(Path(update_call[1]).exists())
        self.assertEqual(remove_call[2]["actor"], self.identity.actor_id)

    def test_unverified_pinned_fetch_never_mutates_catalog(self):
        with patch(
            "ui.desktop.authenticated_skill_catalog.fetch_pinned_skill",
            side_effect=ValueError("github_skill_blob_digest_mismatch"),
        ):
            with self.assertRaises(ValueError):
                self.facade.update(
                    skill_id="example.skill", repository="example/skills",
                    source_path="skills/SKILL.md", commit="b" * 40, confirm=True,
                )
        self.assertEqual(self.created[0].calls, [])

    def test_update_revalidates_session_after_remote_fetch(self):
        verified = {
            "repository": "example/skills", "path": "skills/SKILL.md",
            "commit": "b" * 40, "blob_sha": "c" * 40,
        }
        def expire_session(*args):
            self.sessions.identity = SimpleNamespace(
                actor_id="different-owner", session_id="session-2",
            )
            return verified, b"# Verified skill"
        with patch(
            "ui.desktop.authenticated_skill_catalog.fetch_pinned_skill",
            side_effect=expire_session,
        ):
            with self.assertRaises(PermissionError):
                self.facade.update(
                    skill_id="example.skill", repository="example/skills",
                    source_path="skills/SKILL.md", commit="b" * 40, confirm=True,
                )
        self.assertEqual(self.created[0].calls, [])

    def test_expired_or_replaced_session_blocks_every_operation(self):
        self.sessions.identity = SimpleNamespace(actor_id="different-owner", session_id="session-2")
        with self.assertRaises(PermissionError):
            self.facade.list()
        with self.assertRaises(PermissionError):
            self.facade.revoke("example.skill", confirm=True)
        self.assertEqual(self.created[0].calls, [])

    def test_session_store_failure_fails_closed(self):
        class BrokenSessions:
            def current_identity(self):
                raise OSError("session store unavailable")

        with self.assertRaises(PermissionError):
            AuthenticatedDesktopSkillCatalog(
                identity=self.identity, sessions=BrokenSessions(),
                catalog_factory=lambda *args, **kwargs: self.fail("catalog must not be created"),
            )


if __name__ == "__main__":
    unittest.main()
