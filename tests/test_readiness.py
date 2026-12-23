import unittest

from core.readiness import build_readiness_report


class RuntimeReadinessTests(unittest.TestCase):
    def test_report_contains_platform_and_capability_states(self):
        report = build_readiness_report(
            environ={"YUKI_OLLAMA_MODEL": "example-model"},
            executable_finder=lambda name: None,
            module_finder=lambda name: None,
        )
        data = report.to_dict()
        self.assertTrue(data["python"])
        self.assertTrue(data["operating_system"])
        self.assertTrue(data["architecture"])
        self.assertEqual(data["capabilities"]["ollama_cli"]["status"], "unavailable")
        self.assertEqual(data["capabilities"]["ollama_model_config"]["status"], "configured")
        self.assertEqual(data["capabilities"]["pytorch"]["status"], "unavailable")
        self.assertEqual(data["capabilities"]["onnxruntime"]["status"], "unavailable")

    def test_report_never_claims_model_or_accelerator_is_verified(self):
        report = build_readiness_report(
            environ={"YUKI_OLLAMA_MODEL": "example-model"},
            executable_finder=lambda name: "/usr/bin/ollama",
            module_finder=lambda name: object(),
        ).to_dict()
        self.assertIn("not verified", report["capabilities"]["ollama_cli"]["detail"])
        self.assertIn("not verified", report["capabilities"]["ollama_model_config"]["detail"])
        self.assertIn("not verified", report["capabilities"]["pytorch"]["detail"])
        self.assertIn("not verified", report["capabilities"]["onnxruntime"]["detail"])

    def test_ollama_readiness_redirect_handler_rejects_redirects(self):
        from core.readiness import _RejectRedirectHandler

        handler = _RejectRedirectHandler()
        redirected = handler.redirect_request(
            None, None, 302, "Found", {},
            "http://169.254.169.254/latest/meta-data/",
        )
        self.assertIsNone(redirected)

    def test_ollama_readiness_default_opener_does_not_follow_redirect(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        from core.readiness import _probe_ollama

        requested_paths = []

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                requested_paths.append(self.path)
                self.send_response(302)
                self.send_header(
                    "Location",
                    f"http://127.0.0.1:{self.server.server_port}/redirect-target",
                )
                self.end_headers()

            def log_message(self, format, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = _probe_ollama(
                f"http://127.0.0.1:{server.server_port}", timeout=1.0,
            )
        finally:
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()

        self.assertEqual(result.status, "unavailable")
        self.assertEqual(requested_paths, ["/api/tags"])

    def test_ollama_readiness_probe_rejects_non_success_response(self):
        from core.readiness import _probe_ollama

        class Response:
            status = 302

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        result = _probe_ollama(
            "http://127.0.0.1:11434",
            opener=lambda request, timeout: Response(),
        )
        self.assertEqual(result.status, "unavailable")
        self.assertIn("HTTP 302", result.detail)

    def test_ollama_readiness_rejects_oversized_model_list(self):
        from core.readiness import _probe_ollama

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit):
                self.limit = limit
                return b" " * limit

        result = _probe_ollama(
            "http://127.0.0.1:11434",
            opener=lambda request, timeout: Response(),
        )
        self.assertEqual(result.status, "unavailable")
        self.assertIn("1 MB limit", result.detail)

    def test_ollama_readiness_rejects_invalid_endpoint_and_timeout(self):
        from core.readiness import _probe_ollama

        for endpoint, timeout in (
            ("http://[invalid-ipv6", 1.0),
            ("http://127.0.0.1:11434", True),
            ("http://127.0.0.1:11434", float("inf")),
            ("x" * 2049, 1.0),
        ):
            result = _probe_ollama(endpoint, timeout)
            self.assertEqual(result.status, "unavailable")

    def test_empty_environment_reports_model_unconfigured(self):
        report = build_readiness_report(
            environ={},
            executable_finder=lambda name: None,
            module_finder=lambda name: None,
        )
        self.assertEqual(report.capabilities["ollama_model_config"].status, "unconfigured")

    def test_optional_ai_and_native_toolchains_are_detected_without_execution(self):
        from core.readiness import build_readiness_report

        modules = {"jax", "triton"}
        executables = {"nvcc", "nvidia-smi", "rustc", "cargo", "clang++", "mojo", "max"}
        report = build_readiness_report(
            environ={},
            executable_finder=lambda name: f"/tools/{name}" if name in executables else None,
            module_finder=lambda name: object() if name in modules else None,
        )
        capabilities = report.to_dict()["capabilities"]
        for name in ("jax", "triton", "cuda_toolkit", "cuda_driver_tools",
                     "rust_compiler", "rust_package_manager", "cpp_compiler",
                     "mojo_compiler", "max_runtime"):
            self.assertEqual(capabilities[name]["status"], "detected", name)
            self.assertIn("not verified", capabilities[name]["detail"])

    def test_optional_toolchain_absence_is_explicit(self):
        report = build_readiness_report(
            environ={},
            executable_finder=lambda name: None,
            module_finder=lambda name: None,
        ).to_dict()["capabilities"]
        for name in ("jax", "triton", "cuda_toolkit", "cuda_driver_tools",
                     "rust_compiler", "rust_package_manager", "cpp_compiler",
                     "mojo_compiler", "max_runtime"):
            self.assertEqual(report[name]["status"], "unavailable", name)
            self.assertNotEqual(report[name]["status"], "verified", name)


if __name__ == "__main__":
    unittest.main()

    def test_optional_ai_and_native_toolchains_are_detected_without_execution(self):
        from core.readiness import build_readiness_report

        modules = {"jax", "triton"}
        executables = {"nvcc", "nvidia-smi", "rustc", "cargo", "clang++", "mojo", "max"}
        report = build_readiness_report(
            environ={},
            executable_finder=lambda name: f"/tools/{name}" if name in executables else None,
            module_finder=lambda name: object() if name in modules else None,
        )
        capabilities = report.to_dict()["capabilities"]
        for name in ("jax", "triton", "cuda_toolkit", "cuda_driver_tools",
                     "rust_compiler", "rust_package_manager", "cpp_compiler",
                     "mojo_compiler", "max_runtime"):
            self.assertEqual(capabilities[name]["status"], "detected", name)
            self.assertIn("not verified" if name in {"jax", "triton"} else "not verified" if name in {"cuda_toolkit", "cuda_driver_tools", "rust_compiler", "rust_package_manager", "mojo_compiler", "max_runtime"} else "not verified", capabilities[name]["detail"])

    def test_optional_toolchain_absence_is_explicit_and_never_verified(self):
        report = build_readiness_report(
            environ={},
            executable_finder=lambda name: None,
            module_finder=lambda name: None,
        ).to_dict()["capabilities"]
        for name in ("jax", "triton", "cuda_toolkit", "cuda_driver_tools",
                     "rust_compiler", "rust_package_manager", "cpp_compiler",
                     "mojo_compiler", "max_runtime"):
            self.assertEqual(report[name]["status"], "unavailable", name)
            self.assertNotEqual(report[name]["status"], "verified", name)
