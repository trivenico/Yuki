import os
import unittest
from unittest.mock import patch

from automation.specialist_worker_supervisor import SpecialistWorkerSupervisor
from automation.worker_service import load_supervisor_factory, main


class SpecialistWorkerServiceEntryTests(unittest.TestCase):
    def test_factory_spec_requires_module_callable_syntax(self):
        for value in ("", "os.system", "__import__('os'):system", "os:system;exit"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    load_supervisor_factory(value)

    def test_factory_must_resolve_to_callable(self):
        with self.assertRaises(TypeError):
            load_supervisor_factory("automation.specialist_worker_supervisor:missing_factory")

    def test_valid_factory_resolves_without_executing_it(self):
        factory = load_supervisor_factory(
            "automation.specialist_worker_supervisor:SpecialistWorkerSupervisor"
        )
        self.assertIs(factory, SpecialistWorkerSupervisor)

    def test_missing_factory_configuration_fails_closed(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SystemExit):
                main()

    def test_signal_handlers_defer_shutdown_to_supervisor_cleanup(self):
        from unittest.mock import Mock, patch
        import signal

        supervisor = Mock()
        handlers = {}
        restored = []

        def fake_signal(signum, handler):
            if callable(handler):
                handlers[signum] = handler
                return signal.SIG_DFL
            restored.append(signum)
            return signal.SIG_DFL

        def interrupt_run_loop():
            handlers[signal.SIGTERM](signal.SIGTERM, None)

        supervisor.run_until_shutdown.side_effect = interrupt_run_loop
        with patch.dict(
            os.environ,
            {"YUKI_WORKER_SUPERVISOR_FACTORY": "trusted_module:create_supervisor"},
            clear=True,
        ), patch("automation.worker_service.load_supervisor_factory", return_value=lambda: None), patch(
            "automation.worker_service.build_configured_supervisor", return_value=supervisor
        ), patch("automation.worker_service.signal.signal", side_effect=fake_signal):
            with self.assertRaises(SystemExit) as caught:
                main()

        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        supervisor.request_shutdown.assert_not_called()
        supervisor.close.assert_called_once()
        self.assertCountEqual(restored, [signal.SIGINT, signal.SIGTERM])



    def test_signal_during_factory_loading_is_deferred_until_supervisor_exists(self):
        from unittest.mock import Mock, patch
        import signal

        supervisor = Mock()
        handlers = {}

        def fake_signal(signum, handler):
            if callable(handler):
                handlers[signum] = handler
            return signal.SIG_DFL

        def load_factory(_spec):
            handlers[signal.SIGTERM](signal.SIGTERM, None)
            return lambda: None

        with patch.dict(
            os.environ,
            {"YUKI_WORKER_SUPERVISOR_FACTORY": "trusted_module:create_supervisor"},
            clear=True,
        ), patch("automation.worker_service.load_supervisor_factory", side_effect=load_factory), patch(
            "automation.worker_service.build_configured_supervisor", return_value=supervisor
        ), patch("automation.worker_service.signal.signal", side_effect=fake_signal):
            main()

        supervisor.request_shutdown.assert_called_once()
        supervisor.run_until_shutdown.assert_called_once()
        supervisor.close.assert_called_once()


    def test_startup_signal_fence_failure_still_retries_supervisor_close(self):
        from unittest.mock import Mock, patch
        import signal

        supervisor = Mock()
        supervisor.request_shutdown.side_effect = RuntimeError("partial fence failure")
        handlers = {}

        def fake_signal(signum, handler):
            if callable(handler):
                handlers[signum] = handler
            return signal.SIG_DFL

        def load_factory(_spec):
            handlers[signal.SIGTERM](signal.SIGTERM, None)
            return lambda: None

        with patch.dict(
            os.environ,
            {"YUKI_WORKER_SUPERVISOR_FACTORY": "trusted_module:create_supervisor"},
            clear=True,
        ), patch("automation.worker_service.load_supervisor_factory", side_effect=load_factory), patch(
            "automation.worker_service.build_configured_supervisor", return_value=supervisor
        ), patch("automation.worker_service.signal.signal", side_effect=fake_signal):
            with self.assertRaisesRegex(RuntimeError, "partial fence failure"):
                main()

        supervisor.request_shutdown.assert_called_once()
        supervisor.run_until_shutdown.assert_not_called()
        supervisor.close.assert_called_once()

    def test_signal_exit_is_not_masked_by_final_cleanup_failure(self):
        from unittest.mock import Mock, patch
        import signal

        supervisor = Mock()
        supervisor.close.side_effect = OSError("cleanup unavailable")
        handlers = {}

        def fake_signal(signum, handler):
            if callable(handler):
                handlers[signum] = handler
            return signal.SIG_DFL

        def interrupt_run_loop():
            handlers[signal.SIGTERM](signal.SIGTERM, None)

        supervisor.run_until_shutdown.side_effect = interrupt_run_loop
        with patch.dict(
            os.environ,
            {"YUKI_WORKER_SUPERVISOR_FACTORY": "trusted_module:create_supervisor"},
            clear=True,
        ), patch("automation.worker_service.load_supervisor_factory", return_value=lambda: None), patch(
            "automation.worker_service.build_configured_supervisor", return_value=supervisor
        ), patch("automation.worker_service.signal.signal", side_effect=fake_signal):
            with self.assertRaises(SystemExit) as caught:
                main()

        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        supervisor.close.assert_called_once()

    def test_sigint_uses_keyboard_interrupt_and_still_closes_supervisor(self):
        from unittest.mock import Mock, patch
        import signal

        supervisor = Mock()
        handlers = {}

        def fake_signal(signum, handler):
            if callable(handler):
                handlers[signum] = handler
            return signal.SIG_DFL

        def interrupt_run_loop():
            handlers[signal.SIGINT](signal.SIGINT, None)

        supervisor.run_until_shutdown.side_effect = interrupt_run_loop
        with patch.dict(
            os.environ,
            {"YUKI_WORKER_SUPERVISOR_FACTORY": "trusted_module:create_supervisor"},
            clear=True,
        ), patch("automation.worker_service.load_supervisor_factory", return_value=lambda: None), patch(
            "automation.worker_service.build_configured_supervisor", return_value=supervisor
        ), patch("automation.worker_service.signal.signal", side_effect=fake_signal):
            with self.assertRaises(KeyboardInterrupt):
                main()

        supervisor.request_shutdown.assert_not_called()
        supervisor.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
