"""Run one explicitly authorized, minimal inference request against configured Yuki provider.

Usage: python -m tools.provider_smoke_test --confirm-live-request
This command may transmit the prompt to the configured provider. Never pass secrets.
"""
from __future__ import annotations
import argparse
import json
import time
from dataclasses import asdict, dataclass
from typing import Callable

@dataclass(frozen=True)
class SmokeReport:
    provider: str
    status: str
    elapsed_seconds: float | None
    response_characters: int
    detail: str
    streaming: bool = False
    def to_dict(self):
        return asdict(self)

def run_smoke_test(*, config_loader: Callable, provider_factory: Callable, prompt: str = "Reply with exactly: YUKI_SMOKE_TEST_OK", clock: Callable = time.monotonic, streaming: bool = False) -> SmokeReport:
    """Perform a single real generation; response content is never logged."""
    if type(streaming) is not bool:
        raise TypeError("streaming must be bool.")
    started = clock()
    provider_name = "unknown"
    try:
        config = config_loader()
        provider_name = str(config.get("provider", "unknown")).strip().lower()
        if provider_name == "mock":
            return SmokeReport(provider_name, "fail", None, 0, "Mock provider is not a real language model.")
        provider = provider_factory(config)
        if not callable(getattr(provider, "is_available", None)) or not callable(getattr(provider, "generate", None)):
            return SmokeReport(provider_name, "fail", None, 0, "Configured provider does not satisfy the provider contract.")
        if provider.is_available() is not True:
            return SmokeReport(provider_name, "fail", None, 0, "Provider reports unavailable; no prompt was sent.")
        if streaming:
            stream = getattr(provider, "generate_chat_stream", None)
            if not callable(stream):
                return SmokeReport(provider_name, "fail", None, 0, "Configured provider does not support native chat streaming.", True)
            events = stream(
                messages=[{"role": "user", "content": prompt}],
                tools=[], tool_choice="none",
            )
            final_response = None
            for event in events:
                if not isinstance(event, dict) or final_response is not None:
                    raise RuntimeError("provider_stream_event_invalid")
                event_type = event.get("type")
                if event_type == "text_delta":
                    delta = event.get("text")
                    if not isinstance(delta, str) or not delta or len(delta) > 4096:
                        raise RuntimeError("provider_stream_delta_invalid")
                elif event_type == "response":
                    response = event.get("response")
                    if (not isinstance(response, dict) or not isinstance(response.get("text"), str)
                            or not isinstance(response.get("tool_calls"), dict)
                            or not isinstance(response.get("finish_reason"), (str, type(None)))):
                        raise RuntimeError("provider_stream_final_response_invalid")
                    final_response = response
                else:
                    raise RuntimeError("provider_stream_event_invalid")
            response_text = final_response.get("text") if final_response is not None else None
        else:
            response_text = provider.generate(prompt)
        elapsed = max(0.0, clock() - started)
        if not isinstance(response_text, str) or not response_text.strip():
            return SmokeReport(provider_name, "fail", elapsed, 0, "Provider returned an empty or unsupported response.", streaming)
        mode = "streaming" if streaming else "non-streaming"
        return SmokeReport(provider_name, "pass", elapsed, len(response_text), f"Real {mode} inference returned non-empty text; response content omitted from report.", streaming)
    except Exception as exc:
        elapsed = max(0.0, clock() - started)
        return SmokeReport(provider_name, "fail", elapsed, 0, f"Smoke test failed ({type(exc).__name__}); details withheld.", streaming)

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-live-request", action="store_true", help="confirm that one prompt may be sent to the configured model/provider")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--stream", action="store_true", help="test native provider chat streaming instead of non-streaming generation")
    args = parser.parse_args(argv)
    if not args.confirm_live_request:
        parser.error("refusing to contact a provider without --confirm-live-request")
    from core.config import load_config
    from providers.factory import create_provider
    report = run_smoke_test(config_loader=load_config, provider_factory=lambda config: create_provider(config), streaming=args.stream)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(f"Provider smoke test: {report.status.upper()} ({report.provider})")
        if report.elapsed_seconds is not None:
            print(f"Elapsed seconds: {report.elapsed_seconds:.2f}; response characters: {report.response_characters}")
        print(report.detail)
    return 0 if report.status == "pass" else 1

if __name__ == "__main__":
    raise SystemExit(main())
