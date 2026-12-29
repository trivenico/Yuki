import os
import tempfile
from unittest.mock import patch
import unittest
from pathlib import Path

from automation.authorized_read_tools import (
    AuthorizedReadOnlyTools, SECURE_DESCRIPTOR_ACCESS,
    ToolAuthorizationError, ToolInputError, ToolPrincipal,
)


class AuthorizedReadOnlyToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "workspace"
        self.root.mkdir()
        (self.root / "README.md").write_text("# Yuki\nread-only tool test\n", encoding="utf-8")
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text("def hello():\n    return 'hello'\n", encoding="utf-8")
        (self.root / ".env").write_text("DO_NOT_EXPOSE=secret\n", encoding="utf-8")
        self.audit_events = []
        self.principal = ToolPrincipal("alice", frozenset({"workspace:read"}))
        self.tools = AuthorizedReadOnlyTools(
            self.root,
            audit=self.audit_events.append,
            principal_is_trusted=lambda principal: principal.actor_id == "alice",
        )
        self.addCleanup(self.tools.close)

    def test_registry_is_explicit_and_read_only(self):
        expected = (
            ("workspace.list", "workspace.read", "workspace.search")
            if SECURE_DESCRIPTOR_ACCESS
            else ()
        )
        self.assertEqual(self.tools.tool_names, expected)
        self.assertFalse(any("write" in name or "shell" in name or "exec" in name
                             for name in self.tools.tool_names))

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_list_and_read_workspace_text(self):
        listed = self.tools.execute(principal=self.principal, tool_name="workspace.list",
                                    arguments={"path": "src"})
        self.assertIn("src/app.py", listed.data["entries"])
        read = self.tools.execute(principal=self.principal, tool_name="workspace.read",
                                  arguments={"path": "src/app.py"})
        self.assertIn("def hello()", read.data["content"])
        self.assertTrue(read.data["untrusted_content"])
        self.assertTrue(read.data["read_only"])

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_search_returns_bounded_matches(self):
        result = self.tools.execute(principal=self.principal, tool_name="workspace.search",
                                    arguments={"query": "hello"})
        self.assertTrue(any(match["path"] == "src/app.py" for match in result.data["matches"]))
        self.assertNotIn(".env", str(result.data))

    def test_permission_and_trusted_identity_fail_closed(self):
        untrusted = ToolPrincipal("mallory", frozenset({"workspace:read"}))
        with self.assertRaises(ToolAuthorizationError):
            self.tools.execute(principal=untrusted, tool_name="workspace.read",
                               arguments={"path": "README.md"})
        no_permission = ToolPrincipal("alice", frozenset())
        with self.assertRaises(ToolAuthorizationError):
            self.tools.execute(principal=no_permission, tool_name="workspace.read",
                               arguments={"path": "README.md"})
        with self.assertRaises(ToolAuthorizationError):
            self.tools.execute(principal={"actor_id": "alice", "permissions": ["workspace:read"]},
                               tool_name="workspace.read", arguments={"path": "README.md"})

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_path_traversal_and_secret_files_are_rejected(self):
        for path in ("../outside.txt", ".env", ".env.production", ".git/config"):
            with self.subTest(path=path):
                with self.assertRaises(ToolInputError):
                    self.tools.execute(principal=self.principal, tool_name="workspace.read",
                                       arguments={"path": path})

    def test_unknown_tool_is_denied(self):
        with self.assertRaises(ToolAuthorizationError):
            self.tools.execute(principal=self.principal, tool_name="workspace.write",
                               arguments={"path": "README.md", "content": "changed"})
        self.assertFalse(any("workspace.write" == name for name in self.tools.tool_names))

    def test_audit_failure_prevents_handler_execution(self):
        tools = AuthorizedReadOnlyTools(
            self.root,
            audit=lambda _event: (_ for _ in ()).throw(RuntimeError("audit down")),
            principal_is_trusted=lambda _principal: True,
        )
        self.addCleanup(tools.close)
        with self.assertRaisesRegex(RuntimeError, "audit is unavailable"):
            tools.execute(principal=self.principal, tool_name="workspace.read",
                          arguments={"path": "README.md"})

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_input_and_file_size_limits(self):
        with self.assertRaises(ToolInputError):
            self.tools.execute(principal=self.principal, tool_name="workspace.search",
                               arguments={"query": "x" * 301})
        large = self.root / "large.txt"
        large.write_text("x" * (256 * 1024 + 1), encoding="utf-8")
        with self.assertRaises(ToolInputError):
            self.tools.execute(principal=self.principal, tool_name="workspace.read",
                               arguments={"path": "large.txt"})

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_symlink_cannot_escape_workspace(self):
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("not for this tool", encoding="utf-8")
        link = self.root / "outside-link.txt"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are unavailable on this runner")
        with self.assertRaises(ToolInputError):
            self.tools.execute(principal=self.principal, tool_name="workspace.read",
                               arguments={"path": "outside-link.txt"})

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_strict_json_arguments_reject_nan_tuples_and_custom_objects(self):
        for arguments in (
            {"query": float("nan")},
            {"query": ("not", "json")},
            {"query": object()},
        ):
            with self.subTest(arguments=type(arguments["query"]).__name__):
                with self.assertRaises(ToolInputError):
                    self.tools.execute(
                        principal=self.principal, tool_name="workspace.search",
                        arguments=arguments,
                    )

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_symlink_swap_after_path_validation_fails_closed(self):
        outside = Path(self.tmp.name) / "outside-race.txt"
        outside.write_text("secret outside", encoding="utf-8")
        target = self.root / "race.txt"
        target.write_text("safe before race", encoding="utf-8")
        original = self.tools._safe_path

        def swap_after_validation(value, **kwargs):
            resolved = original(value, **kwargs)
            if value == "race.txt":
                target.unlink()
                target.symlink_to(outside)
            return resolved

        with patch.object(self.tools, "_safe_path", side_effect=swap_after_validation):
            with self.assertRaises(ToolInputError):
                self.tools.execute(
                    principal=self.principal, tool_name="workspace.read",
                    arguments={"path": "race.txt"},
                )

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_hardlinked_external_file_is_rejected(self):
        outside = Path(self.tmp.name) / "outside-hardlink.txt"
        outside.write_text("not workspace-owned", encoding="utf-8")
        link = self.root / "hardlink.txt"
        try:
            os.link(outside, link)
        except OSError:
            self.skipTest("hard links are unavailable on this runner")
        with self.assertRaises(ToolInputError):
            self.tools.execute(
                principal=self.principal, tool_name="workspace.read",
                arguments={"path": "hardlink.txt"},
            )

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_directory_listing_has_a_bounded_enumeration_budget(self):
        for index in range(1_005):
            (self.root / f"entry-{index:04d}.txt").touch()
        result = self.tools.execute(
            principal=self.principal, tool_name="workspace.list",
            arguments={"path": "."},
        )
        self.assertLessEqual(len(result.data["entries"]), 200)
        self.assertTrue(result.data["truncated"])

    def test_workspace_reads_fail_closed_without_secure_descriptor_support(self):
        cases = (
            ("workspace.list", {"path": "."}),
            ("workspace.read", {"path": "README.md"}),
            ("workspace.search", {"query": "Yuki"}),
        )
        if not SECURE_DESCRIPTOR_ACCESS:
            self.assertEqual(self.tools.tool_names, ())
            for tool_name, arguments in cases:
                with self.subTest(tool=tool_name), self.assertRaises(ToolAuthorizationError):
                    self.tools.execute(
                        principal=self.principal, tool_name=tool_name,
                        arguments=arguments,
                    )
            return

        # Simulate losing the pinned descriptor after construction: previously
        # registered tools must still fail closed at execution time.
        self.tools._root_fd = None
        for tool_name, arguments in cases:
            with self.subTest(tool=tool_name), self.assertRaises(ToolInputError):
                self.tools.execute(
                    principal=self.principal, tool_name=tool_name,
                    arguments=arguments,
                )

    def test_unsupported_backend_never_registers_workspace_capabilities(self):
        with patch("automation.authorized_read_tools.SECURE_DESCRIPTOR_ACCESS", False):
            tools = AuthorizedReadOnlyTools(
                self.root,
                audit=self.audit_events.append,
                principal_is_trusted=lambda principal: principal.actor_id == "alice",
            )
        self.addCleanup(tools.close)
        self.assertEqual(tools.tool_names, ())
        with self.assertRaises(ToolAuthorizationError):
            tools.execute(
                principal=self.principal,
                tool_name="workspace.read",
                arguments={"path": "README.md"},
            )

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_audit_events_are_bounded_and_recorded(self):
        self.tools.execute(principal=self.principal, tool_name="workspace.read",
                           arguments={"path": "README.md"})
        self.assertEqual(self.audit_events[0]["outcome"], "started")
        self.assertEqual(self.audit_events[-1]["outcome"], "succeeded")
        self.assertEqual(self.audit_events[-1]["actor_id"], "alice")

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_search_depth_is_bounded(self):
        current = self.root
        for index in range(40):
            current = current / f"level-{index}"
            current.mkdir()
        (current / "deep.txt").write_text("deep needle", encoding="utf-8")
        result = self.tools.execute(
            principal=self.principal, tool_name="workspace.search",
            arguments={"query": "needle"},
        )
        self.assertTrue(result.data["truncated"])
        self.assertEqual(result.data["matches"], [])


if __name__ == "__main__":
    unittest.main()
