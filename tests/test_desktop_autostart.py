import plistlib
import tempfile
import unittest
from pathlib import Path

from ui.desktop.autostart import (
    AutoStartError, WINDOWS_RUN_KEY, _command, _linux_exec, disable, enable, is_enabled,
)
from ui.desktop.launch import _offer_first_run_autostart


class AutoStartTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_first_run_prompt_enables_startup_only_after_explicit_yes(self):
        class Settings:
            def __init__(self): self.values = {}
            def value(self, key, default=False, type=None): return self.values.get(key, default)
            def setValue(self, key, value): self.values[key] = value
        settings = Settings()
        calls = []
        _offer_first_run_autostart(settings, ask=lambda: True, enable=lambda: calls.append('enable'), warn=self.fail)
        self.assertEqual(calls, ['enable'])
        self.assertTrue(settings.values['autostart_prompted'])

    def test_first_run_no_is_remembered_without_registering_startup(self):
        class Settings:
            def __init__(self): self.values = {}
            def value(self, key, default=False, type=None): return self.values.get(key, default)
            def setValue(self, key, value): self.values[key] = value
        settings = Settings()
        asks = []
        enabled = []
        def ask():
            asks.append(True)
            return False
        _offer_first_run_autostart(settings, ask=ask, enable=lambda: enabled.append(True), warn=self.fail)
        _offer_first_run_autostart(settings, ask=ask, enable=lambda: enabled.append(True), warn=self.fail)
        self.assertEqual(len(asks), 1)
        self.assertEqual(enabled, [])

    def test_first_run_registration_failure_is_reported(self):
        class Settings:
            def value(self, key, default=False, type=None): return False
            def setValue(self, key, value): self.saved = (key, value)
        warnings = []
        def fail_enable():
            raise AutoStartError('permission denied')
        _offer_first_run_autostart(Settings(), ask=lambda: True, enable=fail_enable, warn=warnings.append)
        self.assertEqual(len(warnings), 1)
        self.assertIn('permission denied', warnings[0])
    def test_linux_enable_status_and_disable_are_idempotent(self):
        target = enable(
            system="linux", home=self.home,
            executable=self.home / "Yuki App", frozen=True,
        )
        self.assertTrue(target.is_file())
        self.assertTrue(is_enabled(system="linux", home=self.home))
        content = target.read_text(encoding="utf-8")
        self.assertIn('Exec="/', content)
        self.assertIn('Yuki App', content)
        self.assertTrue(disable(system="linux", home=self.home))
        self.assertFalse(disable(system="linux", home=self.home))
        self.assertFalse(is_enabled(system="linux", home=self.home))

    def test_macos_launch_agent_uses_argument_array_and_private_mode(self):
        target = enable(
            system="darwin", home=self.home,
            executable=self.home / "Yuki.app" / "Contents" / "MacOS" / "Yuki",
            frozen=True,
        )
        payload = plistlib.loads(target.read_bytes())
        self.assertEqual(payload["Label"], "com.yuki.desktop")
        self.assertEqual(payload["RunAtLoad"], True)
        self.assertEqual(len(payload["ProgramArguments"]), 1)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertTrue(is_enabled(system="darwin", home=self.home))
        self.assertTrue(disable(system="darwin", home=self.home))
        self.assertFalse(is_enabled(system="darwin", home=self.home))

    def test_linux_exec_escapes_literal_percent_field_codes(self):
        self.assertEqual(
            _linux_exec(["/home/user/100% ready/Yuki"]),
            '"/home/user/100%% ready/Yuki"',
        )

    def test_windows_run_key_uses_single_registry_separators(self):
        self.assertEqual(WINDOWS_RUN_KEY, "Software\\Microsoft\\Windows\\CurrentVersion\\Run")

    def test_source_install_launches_standard_desktop_module(self):
        command = _command(
            self.home / "python", frozen=False, system="linux",
        )
        self.assertEqual(command, [
            str(self.home / "python"), "-m", "ui.desktop.launch",
        ])

    def test_rejects_relative_executable_path(self):
        with self.assertRaises(AutoStartError):
            _command("relative/yuki", frozen=True, system="linux")

    def test_unsupported_platform_fails_closed(self):
        with self.assertRaises(AutoStartError):
            enable(system="unsupported", home=self.home, executable=self.home / "yuki", frozen=True)


if __name__ == "__main__":
    unittest.main()
