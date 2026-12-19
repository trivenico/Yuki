import os
import tempfile
import unittest
from pathlib import Path

from integrated_terminal import _close_owned_provider, prepare_terminal_workspace


class TerminalProviderLifecycleTests(unittest.TestCase):
    def test_terminal_workspace_is_created_with_private_permissions(self):
        with tempfile.TemporaryDirectory() as root:
            workspace = prepare_terminal_workspace({
                "workspace": str(Path(root) / "private" / "nested" / "workspace"),
            })
            self.assertTrue(workspace.is_dir())
            if os.name == "posix":
                for path in (workspace, workspace.parent, workspace.parent.parent):
                    self.assertEqual(path.stat().st_mode & 0o777, 0o700)

    def test_closes_owned_provider_once(self):
        class Provider:
            def __init__(self):
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        provider = Provider()
        _close_owned_provider(provider)
        self.assertEqual(provider.close_calls, 1)

    def test_closes_shared_provider_runtime(self):
        class Runtime:
            def __init__(self):
                self.close_calls = 0
            def close(self):
                self.close_calls += 1

        runtime = Runtime()
        _close_owned_provider(runtime)
        self.assertEqual(runtime.close_calls, 1)

    def test_provider_without_close_is_supported(self):
        _close_owned_provider(object())

    def test_cleanup_failure_is_sanitized_and_does_not_escape(self):
        class Provider:
            def close(self):
                raise OSError("private endpoint and credential details")

        output = []
        _close_owned_provider(Provider(), output.append)
        self.assertEqual(output, ["Yuki: Provider cleanup failed."])
        self.assertNotIn("private endpoint", output[0])

    def test_broken_output_callback_does_not_escape_cleanup(self):
        class Provider:
            def close(self):
                raise OSError("cleanup failed")

        def broken_output(_message):
            raise BrokenPipeError("terminal output closed")

        _close_owned_provider(Provider(), broken_output)


if __name__ == "__main__":
    unittest.main()
