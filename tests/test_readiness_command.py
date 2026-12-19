import json
import unittest

from yuki_cli import run_cli


class FakeReadinessReport:
    def to_dict(self):
        return {
            "python": "3.11.9",
            "implementation": "CPython",
            "operating_system": "Linux",
            "architecture": "x86_64",
            "capabilities": {
                "ollama_server": {
                    "status": "verified",
                    "detail": "tags endpoint responded; inference not tested",
                }
            },
        }


class ReadinessCommandTests(unittest.TestCase):
    def test_doctor_reports_platform_and_capabilities(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: {"provider": "openai"},
            readiness_builder=FakeReadinessReport,
            provider_readiness_builder=lambda _config: {
                "provider": "openai",
                "status": "configured",
                "verified": True,
                "detail": "provider configured",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertEqual(report["python"], "3.11.9")
        self.assertEqual(report["capabilities"]["ollama_server"]["status"], "verified")
        self.assertIn("inference not tested", report["capabilities"]["ollama_server"]["detail"])

    def test_doctor_sanitizes_provider_configuration_failure(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: (_ for _ in ()).throw(RuntimeError("private config details")),
            readiness_builder=FakeReadinessReport,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertEqual(report["provider"]["status"], "configuration_error")
        self.assertNotIn("private config details", output[0])


if __name__ == "__main__":
    unittest.main()
