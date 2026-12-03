"""Loopback-only OpenAI-compatible adapter for llama.cpp servers.

This adapter is intentionally separate from the cloud provider: it accepts
plain HTTP only on literal loopback addresses and never follows redirects.
It does not download models or start a server.
"""
from __future__ import annotations

import ipaddress
import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit


def _reject_json_constant(value: str):
    raise ValueError(f"Non-standard JSON constant is not allowed: {value}")


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _loopback_base_url(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("llama.cpp endpoint must be a loopback HTTP URL.")
    normalized = value.strip().rstrip("/")
    try:
        parsed = urlsplit(normalized)
        host = parsed.hostname
        port = parsed.port
        if not host:
            raise ValueError
        address = ipaddress.ip_address(host)
    except (ValueError, TypeError) as exc:
        raise ValueError("llama.cpp endpoint must use a literal loopback IP address.") from exc
    if (parsed.scheme.lower() != "http" or (port is not None and port == 0) or not address.is_loopback
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/", "/v1")):
        raise ValueError("llama.cpp endpoint must be plain HTTP on loopback without credentials or extra URL components.")
    authority = f"[{host}]" if address.version == 6 else host
    return f"http://{authority}:{port or 8080}/v1"


class LlamaCppProvider:
    """Bounded Chat Completions client for a separately managed local llama.cpp server."""

    availability_scope = "loopback_server_reachable"

    def __init__(self, model: str, *, base_url="http://127.0.0.1:8080/v1", timeout=45):
        if not isinstance(model, str) or not model.strip() or len(model) > 120:
            raise ValueError("Configure a valid llama.cpp model name.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 120:
            raise ValueError("Timeout must be between 1 and 120 seconds.")
        self.base_url = _loopback_base_url(base_url)
        self.model = model.strip()
        self.timeout = timeout
        self._opener = urllib.request.build_opener(_RejectRedirects())

    def _request(self, path, *, payload=None, limit=2_000_000):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path, data=data,
            headers={"Accept": "application/json", **({"Content-Type": "application/json"} if data is not None else {})},
            method="GET" if data is None else "POST",
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(limit + 1)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError("Local llama.cpp request failed; redirects are not followed.") from exc
        if len(raw) > limit:
            raise RuntimeError("llama.cpp response exceeded the configured size limit.")
        try:
            return json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, ValueError) as exc:
            raise RuntimeError("llama.cpp returned invalid JSON.") from exc

    def is_available(self):
        try:
            body = self._request("/models", limit=256_000)
            return isinstance(body, dict) and isinstance(body.get("data"), list)
        except (RuntimeError, ValueError):
            return False

    def generate(self, prompt: str) -> str:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Prompt must be non-empty text.")
        body = self._request("/chat/completions", payload={
            "model": self.model,
            "messages": [{"role": "user", "content": prompt.strip()[:20_000]}],
            "stream": False,
        })
        try:
            text = body["choices"][0]["message"]["content"]
        except (TypeError, KeyError, IndexError) as exc:
            raise RuntimeError("llama.cpp returned an unsupported chat response.") from exc
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("llama.cpp returned no text response.")
        return text.strip()

    def generate_chat(self, *, messages, tools, tool_choice="auto") -> dict:
        if not isinstance(messages, (list, tuple)) or not 1 <= len(messages) <= 128:
            raise ValueError("messages must contain 1 to 128 entries.")
        normalized_messages = []
        total_chars = 0
        for item in messages:
            if not isinstance(item, dict) or set(item) != {"role", "content"}:
                raise ValueError("Each message must contain only role and content.")
            role, content = item["role"], item["content"]
            if not isinstance(role, str) or role not in {"system", "user", "assistant"} or not isinstance(content, str):
                raise ValueError("Message role or content is invalid.")
            total_chars += len(content)
            if total_chars > 100_000:
                raise ValueError("Message transcript exceeds the size limit.")
            normalized_messages.append({"role": role, "content": content})
        if not isinstance(tools, list) or len(tools) > 32:
            raise ValueError("tools must be a list containing at most 32 definitions.")
        if not isinstance(tool_choice, str) or tool_choice not in {"auto", "none", "required"}:
            raise ValueError("tool_choice must be auto, none, or required.")
        names, normalized_tools = set(), []
        for item in tools:
            if not isinstance(item, dict) or set(item) != {"type", "function"} or item["type"] != "function":
                raise ValueError("Each tool must use the OpenAI function-tool schema.")
            function = item["function"]
            if not isinstance(function, dict) or set(function) - {"name", "description", "parameters", "strict"}:
                raise ValueError("Function tool definition contains unsupported fields.")
            name, description, parameters = function.get("name"), function.get("description", ""), function.get("parameters")
            strict = function.get("strict", True)
            try:
                encoded_parameters = json.dumps(
                    parameters, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
                )
            except (TypeError, ValueError, RecursionError) as exc:
                raise ValueError("Function tool parameters must be bounded JSON data.") from exc
            if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", name)
                    or name in names or not isinstance(description, str) or len(description) > 1024
                    or not isinstance(parameters, dict) or len(encoded_parameters.encode("utf-8")) > 8_000
                    or type(strict) is not bool):
                raise ValueError("Function tool definition is invalid.")
            names.add(name)
            normalized_tools.append({"type": "function", "function": {
                "name": name, "description": description, "parameters": parameters,
                "strict": strict,
            }})
        if tool_choice == "required" and not normalized_tools:
            raise ValueError("At least one tool is required.")
        payload = {
            "model": self.model, "messages": normalized_messages,
            "tool_choice": tool_choice, "stream": False,
        }
        if normalized_tools and tool_choice != "none":
            payload["tools"] = normalized_tools
        body = self._request("/chat/completions", payload=payload)
        try:
            choice = body["choices"][0]
            message = choice["message"]
        except (TypeError, KeyError, IndexError) as exc:
            raise RuntimeError("llama.cpp returned an unsupported chat response.") from exc
        if not isinstance(message, dict):
            raise RuntimeError("llama.cpp returned an invalid chat message.")
        content = message.get("content")
        calls = message.get("tool_calls", [])
        if content is not None and not isinstance(content, str):
            raise RuntimeError("llama.cpp returned invalid message content.")
        if not isinstance(calls, list) or len(calls) > 5:
            raise RuntimeError("llama.cpp returned an invalid number of tool calls.")
        normalized_calls, seen_ids = [], set()
        for index, call in enumerate(calls):
            try:
                if not isinstance(call, dict) or set(call) - {"id", "type", "function", "index"}:
                    raise ValueError("unsupported tool-call envelope")
                if call.get("type", "function") != "function":
                    raise ValueError("unsupported tool-call type")
                call_id = call.get("id") or f"llamacpp_{index + 1}"
                function = call["function"]
                if not isinstance(function, dict) or set(function) != {"name", "arguments"}:
                    raise ValueError("unsupported function-call envelope")
                name = function["name"]
                raw_arguments = function["arguments"]
                arguments = json.loads(raw_arguments, parse_constant=_reject_json_constant) if isinstance(raw_arguments, str) else raw_arguments
            except (AttributeError, TypeError, KeyError, ValueError) as exc:
                raise RuntimeError("llama.cpp returned malformed tool-call data.") from exc
            if (not isinstance(call_id, str) or not call_id or len(call_id) > 64
                    or call_id in seen_ids or not isinstance(name, str) or name not in names or not isinstance(arguments, dict)):
                raise RuntimeError("llama.cpp returned an unrecognized tool call.")
            seen_ids.add(call_id)
            normalized_calls.append({"id": call_id, "name": name, "arguments": arguments})
        if tool_choice == "none" and normalized_calls:
            raise RuntimeError("llama.cpp returned tool calls when tool_choice was none.")
        if tool_choice == "required" and not normalized_calls:
            raise RuntimeError("llama.cpp did not return a required tool call.")
        envelope = {"tool_calls": normalized_calls}
        from core.structured_tool_protocol import parse_tool_calls
        try:
            parse_tool_calls(json.dumps(envelope, ensure_ascii=False))
        except ValueError as exc:
            raise RuntimeError("llama.cpp returned tool calls outside Yuki's protocol limits.") from exc
        return {"text": content or "", "tool_calls": envelope, "finish_reason": choice.get("finish_reason")}
