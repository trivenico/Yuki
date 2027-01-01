"""Optional Playwright browser reader. Navigation is HTTPS allow-list-only."""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit


class BrowserAutomationError(RuntimeError):
    """A browser operation was rejected or failed safely."""


class SafeBrowser:
    """Read-only visible browser with bounded, allow-listed navigation.

    Host checks are repeated for every browser request (including subresources
    and redirects). Deployments must additionally enforce network egress policy:
    DNS validation alone cannot pin the address used by the browser connection.
    """

    def __init__(self, *, allowed_hosts=(), timeout_ms=10000, headless=False):
        if not isinstance(allowed_hosts, (tuple, list, set, frozenset)):
            raise TypeError("allowed_hosts must be a collection of exact hostnames.")
        normalized = set()
        for value in allowed_hosts:
            if not isinstance(value, str) or not value or len(value) > 253:
                raise ValueError("browser allow-list entries must be bounded hostnames.")
            host = value.lower().rstrip(".")
            if any(
                char in host for char in ("/", "\\", ":", "@", "*", " ")
            ):
                raise ValueError("browser allow-list entries must be exact hostnames.")
            try:
                host.encode("ascii")
            except UnicodeEncodeError as exc:
                raise ValueError("browser allow-list hostnames must use ASCII/IDNA form.") from exc
            if not host or any(not label or len(label) > 63 for label in host.split(".")):
                raise ValueError("browser allow-list hostname is malformed.")
            normalized.add(host)
        if type(timeout_ms) is not int or not 100 <= timeout_ms <= 120000:
            raise ValueError("timeout_ms must be an integer from 100 to 120000.")
        if type(headless) is not bool:
            raise TypeError("headless must be a boolean.")
        self.allowed_hosts = frozenset(normalized)
        self.timeout_ms = timeout_ms
        self.headless = headless

    @staticmethod
    def _public_addresses(host: str) -> bool:
        try:
            addresses = {
                item[4][0]
                for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            }
            return bool(addresses) and all(
                ipaddress.ip_address(address).is_global for address in addresses
            )
        except (OSError, ValueError, IndexError, TypeError):
            return False

    def _validate(self, url):
        if not isinstance(url, str) or not url.strip() or len(url) > 2048:
            raise BrowserAutomationError("URL must be a bounded non-empty string.")
        try:
            parts = urlsplit(url.strip())
            host = (parts.hostname or "").lower().rstrip(".")
            port = parts.port
        except ValueError as exc:
            raise BrowserAutomationError("URL is malformed.") from exc
        if (
            parts.scheme.lower() != "https"
            or not host
            or parts.username is not None
            or parts.password is not None
            or port not in (None, 443)
            or parts.fragment
            or any(ord(char) < 0x21 or ord(char) == 0x7f for char in url)
        ):
            raise BrowserAutomationError("Only public HTTPS URLs on port 443 are accepted.")
        if not self.allowed_hosts or host not in self.allowed_hosts:
            raise BrowserAutomationError("Host is not on the explicit browser allow-list.")
        if not self._public_addresses(host):
            raise BrowserAutomationError("Non-public or unresolved destinations are blocked.")
        return url.strip()

    def _validate_request(self, url: str) -> bool:
        try:
            self._validate(url)
            return True
        except BrowserAutomationError:
            return False

    def read_page(self, url):
        safe_url = self._validate(url)
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise BrowserAutomationError(
                "Install requirements-browser.txt to enable Playwright."
            ) from exc

        try:
            with sync_playwright() as playwright:
                browser = None
                context = None
                try:
                    browser = playwright.chromium.launch(headless=self.headless)
                    context = browser.new_context(
                        accept_downloads=False,
                        service_workers="block",
                        java_script_enabled=False,
                    )
                    page = context.new_page()
                    page.set_default_navigation_timeout(self.timeout_ms)

                    def guard_request(route):
                        if self._validate_request(route.request.url):
                            route.continue_()
                        else:
                            route.abort()

                    page.route("**/*", guard_request)
                    response = page.goto(
                        safe_url, wait_until="domcontentloaded"
                    )
                    final_url = page.url
                    # A final check is defense in depth; request interception
                    # rejects disallowed redirect hops before navigation.
                    self._validate(final_url)
                    status = response.status if response else None
                    title = page.title()[:300]
                    text = page.locator("body").inner_text(
                        timeout=self.timeout_ms
                    )[:12000]
                    return {
                        "url": final_url,
                        "status": status,
                        "title": title,
                        "text": text,
                        "untrusted_content": True,
                        "interaction": "read-only",
                    }
                finally:
                    # Close child resources while the Playwright driver is
                    # still running; its context manager stops the driver next.
                    if context is not None:
                        try:
                            context.close()
                        except Exception:
                            pass
                    if browser is not None:
                        try:
                            browser.close()
                        except Exception:
                            pass
        except BrowserAutomationError:
            raise
        except Exception as exc:
            raise BrowserAutomationError(
                f"Browser operation failed safely ({type(exc).__name__})."
            ) from exc
