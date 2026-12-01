from pathlib import Path
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ExecutionGateImageContractTests(unittest.TestCase):
    def test_project_installs_the_gate_console_entrypoint(self):
        with (ROOT / "pyproject.toml").open("rb") as stream:
            project = tomllib.load(stream)
        self.assertEqual(
            project["project"]["scripts"]["yuki-execution-gate"],
            "core.execution_gate:main",
        )

    def test_gate_image_installs_package_and_starts_gate_as_entrypoint(self):
        dockerfile = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY pyproject.toml README.md ./", dockerfile)
        self.assertIn("COPY core ./core", dockerfile)
        self.assertIn("pip install --no-cache-dir .", dockerfile)
        self.assertNotIn("requirements.txt", dockerfile)
        self.assertNotIn("pip install --no-cache-dir -r", dockerfile)
        self.assertIn("test -x /usr/local/bin/yuki-execution-gate", dockerfile)
        self.assertIn(
            'ENTRYPOINT ["/usr/local/bin/yuki-execution-gate"]',
            dockerfile,
        )
        self.assertNotIn('CMD ["python", "main.py"]', dockerfile)

    def test_docker_build_context_excludes_local_secrets_and_private_state(self):
        rules = (ROOT / ".dockerignore").read_text(encoding="utf-8")
        for pattern in (
            ".env", ".env.*", "*.pem", "*.key", "credentials.json",
            "token.json", "YukiData", ".yuki", "BACKUP", "*.sqlite3",
        ):
            self.assertIn(pattern, rules)

    def test_ci_builds_minimal_image_and_exercises_real_gate_entrypoint(self):
        workflow = (
            ROOT / ".github" / "workflows" / "execution-gate-image.yml"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "docker build --pull --file docker/Dockerfile",
            workflow,
        )
        self.assertIn(
            "docker run --rm yuki-execution-gate:ci --help",
            workflow,
        )
        self.assertIn(
            "authorization failed: ExecutionGateTransportError",
            workflow,
        )
        self.assertIn('test "$result" -eq 126', workflow)
        self.assertIn('test "$(id -u)" = "10001"', workflow)


if __name__ == "__main__":
    unittest.main()
