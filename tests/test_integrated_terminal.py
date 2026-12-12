import unittest

from integrated_terminal import _close_owned_provider


class TerminalProviderLifecycleTests(unittest.TestCase):
    def test_closes_owned_provider_once(self):
        class Provider:
            def __init__(self):
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        provider = Provider()
        _close_owned_provider(provider)
        self.assertEqual(provider.close_calls, 1)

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


if __name__ == "__main__":
    unittest.main()
