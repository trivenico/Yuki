import sys
import types
import unittest
from unittest import mock
from unittest.mock import patch

from automation.browser import BrowserAutomationError, SafeBrowser


PUBLIC_DNS = [(None, None, None, None, ("93.184.216.34", 443))]


class SafeBrowserTests(unittest.TestCase):
    def setUp(self):
        self.browser = SafeBrowser(allowed_hosts=("example.com",))

    @patch("automation.browser.socket.getaddrinfo", return_value=PUBLIC_DNS)
    def test_accepts_only_allowlisted_public_https_origin(self, _dns):
        self.assertEqual(
            self.browser._validate("https://example.com/path"),
            "https://example.com/path",
        )
        with self.assertRaises(BrowserAutomationError):
            self.browser._validate("https://other.example/path")
        with self.assertRaises(BrowserAutomationError):
            self.browser._validate("http://example.com/path")
        with self.assertRaises(BrowserAutomationError):
            self.browser._validate("https://example.com:444/path")
        with self.assertRaises(BrowserAutomationError):
            self.browser._validate("https://user@example.com/path")

    @patch(
        "automation.browser.socket.getaddrinfo",
        return_value=[(None, None, None, None, ("127.0.0.1", 443))],
    )
    def test_rejects_private_dns_answers(self, _dns):
        with self.assertRaises(BrowserAutomationError):
            self.browser._validate("https://example.com")

    def test_rejects_url_fragments_and_control_characters(self):
        for url in (
            "https://example.com/path#fragment",
            "https://example.com/path\nheader",
            "https://example.com/path\x7f",
        ):
            with self.subTest(url=repr(url)), self.assertRaises(BrowserAutomationError):
                self.browser._validate(url)

    @patch("automation.browser.socket.getaddrinfo", side_effect=OSError("DNS unavailable"))
    def test_rejects_unresolved_hosts(self, _dns):
        with self.assertRaises(BrowserAutomationError):
            self.browser._validate("https://example.com")

    def test_constructor_validates_allowlist_and_limits(self):
        with self.assertRaises(ValueError):
            SafeBrowser(allowed_hosts=("*",))
        with self.assertRaises(ValueError):
            SafeBrowser(allowed_hosts=("example.com:443",))
        with self.assertRaises(ValueError):
            SafeBrowser(allowed_hosts=("example.com",), timeout_ms=0)
        with self.assertRaises(TypeError):
            SafeBrowser(allowed_hosts=("example.com",), headless=1)

    @patch("automation.browser.socket.getaddrinfo", return_value=PUBLIC_DNS)
    def test_browser_and_context_are_closed_after_success(self, _dns):
        class Page:
            url = "https://example.com/final"

            def set_default_navigation_timeout(self, _timeout):
                pass

            def route(self, _pattern, handler):
                self.guard = handler

            def goto(self, _url, wait_until):
                self.assert_wait = wait_until

                class Route:
                    def __init__(self, url):
                        self.request = types.SimpleNamespace(url=url)
                        self.continued = mock.Mock()
                        self.aborted = mock.Mock()

                    def continue_(self):
                        self.continued()

                    def abort(self):
                        self.aborted()

                allowed = Route("https://example.com/script.js")
                blocked = Route("https://not-allowed.example/script.js")
                self.guard(allowed)
                self.guard(blocked)
                self.allowed_route = allowed
                self.blocked_route = blocked
                return types.SimpleNamespace(status=200)

            def title(self):
                return "Example"

            def locator(self, _selector):
                return types.SimpleNamespace(inner_text=lambda timeout: "Page text")

        page = Page()
        context = types.SimpleNamespace(
            new_page=lambda: page,
            close=mock.Mock(),
        )
        context_options = {}
        browser = types.SimpleNamespace(
            new_context=lambda **kwargs: (context_options.update(kwargs), context)[1],
            close=unittest.mock.Mock(),
        )
        playwright = types.SimpleNamespace(chromium=types.SimpleNamespace(
            launch=lambda **_kwargs: browser
        ))

        lifecycle = []
        original_context_close = context.close
        original_browser_close = browser.close
        context_close = context.close
        browser_close = browser.close
        context.close = lambda: (lifecycle.append("context.close"), original_context_close())[1]
        browser.close = lambda: (lifecycle.append("browser.close"), original_browser_close())[1]

        class PlaywrightManager:
            def __enter__(self):
                return playwright

            def __exit__(self, *_args):
                lifecycle.append("playwright.stop")
                return False

        sync_api = types.ModuleType("playwright.sync_api")
        sync_api.sync_playwright = lambda: PlaywrightManager()
        package = types.ModuleType("playwright")
        package.__path__ = []
        with patch.dict(sys.modules, {
            "playwright": package,
            "playwright.sync_api": sync_api,
        }):
            result = self.browser.read_page("https://example.com")

        self.assertEqual(result["status"], 200)
        self.assertEqual(result["interaction"], "read-only")
        self.assertFalse(context_options["java_script_enabled"])
        self.assertFalse(context_options["accept_downloads"])
        self.assertEqual(context_options["service_workers"], "block")
        page.allowed_route.continued.assert_called_once()
        page.blocked_route.aborted.assert_called_once()
        context_close.assert_called_once()
        browser_close.assert_called_once()
        self.assertEqual(lifecycle, ["context.close", "browser.close", "playwright.stop"])

    @patch("automation.browser.socket.getaddrinfo", return_value=PUBLIC_DNS)
    def test_browser_resources_are_closed_when_navigation_fails(self, _dns):
        context_close = unittest.mock.Mock()
        browser_close = unittest.mock.Mock()
        page = types.SimpleNamespace(
            set_default_navigation_timeout=lambda _timeout: None,
            route=lambda *_args: None,
            goto=lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("navigation")),
        )
        context = types.SimpleNamespace(new_page=lambda: page, close=context_close)
        browser = types.SimpleNamespace(
            new_context=lambda **_kwargs: context,
            close=browser_close,
        )
        playwright = types.SimpleNamespace(chromium=types.SimpleNamespace(
            launch=lambda **_kwargs: browser
        ))

        class PlaywrightManager:
            def __enter__(self):
                return playwright

            def __exit__(self, *_args):
                return False

        sync_api = types.ModuleType("playwright.sync_api")
        sync_api.sync_playwright = lambda: PlaywrightManager()
        package = types.ModuleType("playwright")
        package.__path__ = []
        with patch.dict(sys.modules, {
            "playwright": package,
            "playwright.sync_api": sync_api,
        }):
            with self.assertRaises(BrowserAutomationError):
                self.browser.read_page("https://example.com")
        context_close.assert_called_once()
        browser_close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
