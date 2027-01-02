"""Tests for the killable local Ollama provider execution boundary."""
import json
import multiprocessing
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from providers.isolated_ollama import (
    IsolatedOllamaExecutor,
    ProviderDeadlineExceeded,
    ProviderCancelled,
    ProviderProcessError,
)
from providers.ollama import OllamaProvider


class _Handler(BaseHTTPRequestHandler):
    trickle = False
    never_returns = False

    def log_message(self, *_args):
        return

    def do_GET(self):
        body = json.dumps({"models": [{"name": "test-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if type(self).never_returns:
            time.sleep(10)
            return
        if type(self).trickle:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "4096")
            self.end_headers()
            try:
                for _ in range(4096):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.04)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return
        body = json.dumps({"message": {"content": "isolated response"}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class IsolatedOllamaExecutorTests(unittest.TestCase):
    def setUp(self):
        _Handler.trickle = False
        _Handler.never_returns = False
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server_thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.server_thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server_thread.join, 2)
        self.addCleanup(self.server.shutdown)
        self.provider = OllamaProvider(
            base_url=f"http://127.0.0.1:{self.server.server_port}",
            model="test-model",
            timeout=10,
        )
        self.executor = IsolatedOllamaExecutor()

    def test_spawned_child_executes_allowlisted_provider_operations(self):
        self.assertTrue(self.executor.execute(
            self.provider, "is_available", deadline_seconds=3
        ))
        result = self.executor.execute(
            self.provider,
            "generate_chat",
            deadline_seconds=3,
            messages=[{"role": "user", "content": "hello"}],
            tools=[],
        )
        self.assertEqual(result["text"], "isolated response")

    def test_trickling_provider_is_terminated_at_wall_clock_deadline(self):
        _Handler.trickle = True
        started = time.monotonic()
        with self.assertRaises(ProviderDeadlineExceeded):
            self.executor.execute(
                self.provider,
                "generate_chat",
                deadline_seconds=0.5,
                messages=[{"role": "user", "content": "hello"}],
                tools=[],
            )
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertFalse(any(
            child.name == "yuki-ollama-provider" and child.is_alive()
            for child in multiprocessing.active_children()
        ))

    def test_provider_that_never_returns_is_terminated(self):
        _Handler.never_returns = True
        started = time.monotonic()
        with self.assertRaises(ProviderDeadlineExceeded):
            self.executor.execute(
                self.provider,
                "generate_chat",
                deadline_seconds=0.5,
                messages=[{"role": "user", "content": "hello"}],
                tools=[],
            )
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertFalse(any(
            child.name == "yuki-ollama-provider" and child.is_alive()
            for child in multiprocessing.active_children()
        ))

    def test_lease_loss_cancels_provider_child_before_its_deadline(self):
        _Handler.never_returns = True
        cancelled = threading.Event()
        threading.Timer(0.35, cancelled.set).start()
        started = time.monotonic()
        with self.assertRaises(ProviderCancelled):
            self.executor.execute(
                self.provider,
                "generate_chat",
                deadline_seconds=5,
                messages=[{"role": "user", "content": "hello"}],
                tools=[],
                cancel_event=cancelled,
            )
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertFalse(any(
            child.name == "yuki-ollama-provider" and child.is_alive()
            for child in multiprocessing.active_children()
        ))

    def test_non_finite_provider_deadlines_are_rejected_before_spawn(self):
        for deadline in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(deadline=deadline):
                with self.assertRaisesRegex(ValueError, "invalid_provider_deadline"):
                    self.executor.execute(
                        self.provider, "is_available", deadline_seconds=deadline
                    )

    def test_boolean_provider_deadlines_are_rejected_before_spawn(self):
        for deadline in (True, False):
            with self.subTest(deadline=deadline):
                with self.assertRaisesRegex(ValueError, "invalid_provider_deadline"):
                    self.executor.execute(
                        self.provider, "is_available", deadline_seconds=deadline
                    )
        self.assertEqual(multiprocessing.active_children(), [])

    def test_parent_accepts_only_exact_child_error_envelope(self):
        from providers.isolated_ollama import _validate_provider_envelope

        with self.assertRaisesRegex(ProviderProcessError, "operation_failed"):
            _validate_provider_envelope(
                {"ok": False, "error": "provider_operation_failed"},
                "is_available",
                1024,
            )
        with self.assertRaisesRegex(ProviderProcessError, "invalid_envelope"):
            _validate_provider_envelope(
                {"ok": False, "error": "provider_operation_failed", "extra": 1},
                "is_available",
                1024,
            )

    def test_parent_rejects_extra_or_malformed_child_envelope_fields(self):
        from providers.isolated_ollama import _validate_provider_envelope

        with self.assertRaisesRegex(ProviderProcessError, "invalid_envelope"):
            _validate_provider_envelope(
                {"ok": True, "value": True, "extra": "unexpected"},
                "is_available",
                1024,
            )
        with self.assertRaisesRegex(ProviderProcessError, "invalid_value"):
            _validate_provider_envelope(
                {"ok": True, "value": "true"},
                "is_available",
                1024,
            )

    def test_parent_rejects_malformed_chat_result_schema(self):
        from providers.isolated_ollama import _validate_provider_envelope

        valid = {
            "text": "hello",
            "tool_calls": {"tool_calls": []},
            "finish_reason": "stop",
        }
        self.assertEqual(
            _validate_provider_envelope(
                {"ok": True, "value": valid}, "generate_chat", 1024
            ),
            valid,
        )
        malformed = (
            {**valid, "tool_calls": {"tool_calls": [
                {"id": "bad id", "name": "search", "arguments": {}}
            ]}},
            {**valid, "tool_calls": {"tool_calls": [
                {"id": "call_1", "name": "search", "arguments": {}},
                {"id": "call_1", "name": "search", "arguments": {}},
            ]}},
            {**valid, "finish_reason": "tool_calls"},
            {**valid, "unexpected": "field"},
            {**valid, "tool_calls": []},
            {**valid, "finish_reason": "unknown"},
            {**valid, "tool_calls": {"tool_calls": [], "extra": True}},
        )
        for value in malformed:
            with self.subTest(value=value):
                with self.assertRaisesRegex(
                    ProviderProcessError, "invalid_value"
                ):
                    _validate_provider_envelope(
                        {"ok": True, "value": value},
                        "generate_chat",
                        1024,
                    )

    def test_parent_bounds_child_generated_text_before_returning_it(self):
        from providers.isolated_ollama import _validate_provider_envelope

        with self.assertRaisesRegex(ProviderProcessError, "oversized_value"):
            _validate_provider_envelope(
                {"ok": True, "value": {
                    "text": "x" * 9,
                    "tool_calls": {"tool_calls": []},
                    "finish_reason": "stop",
                }},
                "generate_chat",
                8,
            )
        valid_value = {
            "text": "safe",
            "tool_calls": {"tool_calls": []},
            "finish_reason": "stop",
        }
        self.assertEqual(
            _validate_provider_envelope(
                {"ok": True, "value": valid_value},
                "generate_chat",
                8,
            ),
            valid_value,
        )

    def test_child_protocol_json_rejects_duplicate_keys_and_non_finite_numbers(self):
        from providers.isolated_ollama import _strict_json_loads

        with self.assertRaisesRegex(ValueError, "duplicate_json_key"):
            _strict_json_loads('{"ok":true,"ok":false}')
        with self.assertRaisesRegex(ValueError, "non_finite_json_constant"):
            _strict_json_loads('{"value":NaN}')

    def test_child_protocol_json_rejects_excessive_nesting(self):
        from providers.isolated_ollama import _strict_json_loads

        payload = "[" * 3000 + "]" * 3000
        with self.assertRaisesRegex(ValueError, "json_nesting_limit_exceeded"):
            _strict_json_loads(payload)

    def test_generation_request_is_rejected_before_spawn_when_not_json_safe(self):
        with self.assertRaisesRegex(ValueError, "finite_json"):
            self.executor.execute(
                self.provider, "generate_chat", deadline_seconds=1,
                messages=[{"role": "user", "content": {1, 2}}],
                tools=[],
            )

    def test_oversized_generation_request_is_rejected_before_spawn(self):
        with self.assertRaisesRegex(ValueError, "ipc_limit"):
            self.executor.execute(
                self.provider, "generate_chat", deadline_seconds=1,
                messages=[{"role": "user", "content": "x" * 1_100_000}],
                tools=[],
            )

    def test_generation_request_count_limits_are_checked_before_spawn(self):
        with self.assertRaisesRegex(ValueError, "message_count"):
            self.executor.execute(
                self.provider, "generate_chat", deadline_seconds=1,
                messages=[{"role": "user", "content": "x"}] * 129,
                tools=[],
            )
        with self.assertRaisesRegex(ValueError, "tool_count"):
            self.executor.execute(
                self.provider, "generate_chat", deadline_seconds=1,
                messages=[{"role": "user", "content": "x"}],
                tools=[{}] * 33,
            )

    def test_subclasses_are_not_silently_run_outside_the_process_boundary(self):
        class DerivedProvider(OllamaProvider):
            pass
        derived = DerivedProvider(
            base_url=f"http://127.0.0.1:{self.server.server_port}",
            model="test-model",
            timeout=10,
        )
        with self.assertRaisesRegex(TypeError, "exact_OllamaProvider"):
            self.executor.execute(
                derived, "is_available", deadline_seconds=1
            )


    def test_process_start_failure_closes_both_ipc_endpoints(self):
        from unittest.mock import patch

        class Connection:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        class Process:
            def __init__(self):
                self.closed = False

            def start(self):
                raise OSError("spawn unavailable")

            def close(self):
                self.closed = True

        class Context:
            def __init__(self):
                self.parent = Connection()
                self.child = Connection()
                self.process = Process()

            def Pipe(self, *, duplex):
                self.assert_duplex = duplex
                return self.parent, self.child

            def Process(self, **_kwargs):
                return self.process

        context = Context()
        with patch(
            "providers.isolated_ollama.multiprocessing.get_context",
            return_value=context,
        ):
            executor = IsolatedOllamaExecutor()

        with self.assertRaisesRegex(OSError, "spawn unavailable"):
            executor.execute(
                self.provider, "is_available", deadline_seconds=1
            )

        self.assertFalse(context.assert_duplex)
        self.assertTrue(context.parent.closed)
        self.assertTrue(context.child.closed)
        self.assertTrue(context.process.closed)


    def test_child_exit_without_result_fails_and_reaps_process(self):
        from unittest.mock import patch

        class Connection:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

            def poll(self, _timeout=0):
                return False

        class Process:
            def __init__(self):
                self.closed = False
                self.join_calls = []

            def start(self):
                return None

            def is_alive(self):
                return False

            def join(self, timeout):
                self.join_calls.append(timeout)

            def close(self):
                self.closed = True

        class Context:
            def __init__(self):
                self.parent = Connection()
                self.child = Connection()
                self.process = Process()

            def Pipe(self, *, duplex):
                self.assert_duplex = duplex
                return self.parent, self.child

            def Process(self, **_kwargs):
                return self.process

        context = Context()
        with patch(
            "providers.isolated_ollama.multiprocessing.get_context",
            return_value=context,
        ):
            executor = IsolatedOllamaExecutor()

        with self.assertRaisesRegex(
            ProviderProcessError, "child_exited_without_result"
        ):
            executor.execute(
                self.provider, "is_available", deadline_seconds=1
            )

        self.assertFalse(context.assert_duplex)
        self.assertTrue(context.parent.closed)
        self.assertTrue(context.child.closed)
        self.assertTrue(context.process.closed)
        self.assertEqual(context.process.join_calls, [0])


    def test_unreaped_child_preserves_cleanup_error_without_closing_live_process(self):
        from unittest.mock import patch

        class Connection:
            def close(self):
                pass

        class Process:
            def __init__(self):
                self.closed = False

            def start(self):
                return None

            def is_alive(self):
                return True

            def join(self, _timeout):
                pass

            def terminate(self):
                pass

            def kill(self):
                pass

            def close(self):
                self.closed = True

        class Context:
            def __init__(self):
                self.process = Process()

            def Pipe(self, *, duplex):
                return Connection(), Connection()

            def Process(self, **_kwargs):
                return self.process

        context = Context()
        with patch(
            "providers.isolated_ollama.multiprocessing.get_context",
            return_value=context,
        ):
            executor = IsolatedOllamaExecutor()

        with self.assertRaisesRegex(ProviderProcessError, "would_not_terminate"):
            executor.execute(
                self.provider, "is_available", deadline_seconds=1
            )
        self.assertFalse(context.process.closed)

    def test_process_cleanup_escalates_from_terminate_to_kill(self):
        class Process:
            def __init__(self):
                self.alive_checks = iter((True, True, True, False))
                self.join_calls = []
                self.terminated = False
                self.killed = False

            def is_alive(self):
                return next(self.alive_checks)

            def join(self, timeout):
                self.join_calls.append(timeout)

            def terminate(self):
                self.terminated = True

            def kill(self):
                self.killed = True

        process = Process()
        IsolatedOllamaExecutor._stop_process(process)

        self.assertTrue(process.terminated)
        self.assertTrue(process.killed)
        self.assertEqual(len(process.join_calls), 3)


if __name__ == "__main__":
    unittest.main()
