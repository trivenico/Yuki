import plistlib
import tempfile
import unittest
from pathlib import Path

from ui.desktop.autostart import (
    AutoStartError, _command, disable, enable, is_enabled,
)


class AutoStartTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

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
