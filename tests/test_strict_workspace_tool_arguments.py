"""Regression tests for strict JSON workspace-tool argument boundaries."""
import math
import tempfile
import unittest
from pathlib import Path

from automation.authorized_read_tools import (
    AuthorizedReadOnlyTools,
    SECURE_DESCRIPTOR_ACCESS,
    ToolInputError,
    ToolPrincipal,
)


class _DictSubclass(dict):
    """A mapping that is not an exact JSON object produced by json.loads."""


class StrictWorkspaceToolArgumentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.events = []
        self.tools = AuthorizedReadOnlyTools(
            Path(self.tmp.name),
            audit=self.events.append,
            principal_is_trusted=lambda principal: principal.actor_id == "worker",
        )
        self.addCleanup(self.tools.close)
        self.principal = ToolPrincipal("worker", frozenset({"workspace:read"}))

    def assert_rejected_before_execution(self, arguments, expected_code):
        with self.assertRaises(ToolInputError):
            self.tools.execute(
                principal=self.principal,
                tool_name="workspace.list",
                arguments=arguments,
            )
        self.assertEqual([event["outcome"] for event in self.events], ["rejected"])
        self.assertEqual(self.events[0]["code"], expected_code)

    def test_dict_subclass_is_not_accepted_as_json_object(self):
        self.assert_rejected_before_execution(
            _DictSubclass(path="."), "invalid_arguments",
        )

    def test_non_finite_number_is_rejected_before_tool_execution(self):
        self.assert_rejected_before_execution(
            {"path": math.nan}, "arguments_not_json",
        )

    def test_nested_non_finite_number_is_rejected_before_tool_execution(self):
        self.assert_rejected_before_execution(
            {"path": ".", "metadata": [math.inf]}, "arguments_not_json",
        )

    @unittest.skipUnless(
        SECURE_DESCRIPTOR_ACCESS,
        "secure descriptor-relative workspace access is unavailable",
    )
    def test_exact_bounded_json_object_reaches_authorized_handler(self):
        result = self.tools.execute(
            principal=self.principal,
            tool_name="workspace.list",
            arguments={"path": "."},
        )
        self.assertEqual(result.data["entries"], [])
        self.assertEqual(
            [event["outcome"] for event in self.events],
            ["started", "succeeded"],
        )


if __name__ == "__main__":
    unittest.main()
