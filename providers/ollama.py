"""Local Ollama chat/generation adapter using only the Python standard library."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
import re
from urllib.parse import urlsplit


class OllamaProvider:
    supports_concurrent_calls = True
    """Talk to a local or HTTPS Ollama endpoint; never silently routes to cloud."""

    availability_scope = "server_and_model_verified"

    def __init__(self, base_url="http://127.0.0.1:11434", model="", timeout=45, *, embedding_model=None):
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("Ollama base URL is required.")
        parsed = urlsplit(base_url.strip().rstrip("/"))
        host = parsed.hostname
        try:
            parsed.port
        except ValueError as exc:
            raise ValueError("Invalid Ollama port.") from exc
        loopback = host == "localhost"
        if host:
            import ipaddress
            try:
                loopback = loopback or ipaddress.ip_address(host).is_loopback
            except ValueError:
                pass
        if (parsed.scheme != "https" and not (parsed.scheme == "http" and loopback)
                or not host or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("Ollama must use HTTPS or loopback HTTP without URL credentials.")
        if not isinstance(model, str) or not model.strip() or len(model) > 120:
            raise ValueError("Configure a valid Ollama model name.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 120:
            raise ValueError("Timeout must be between 1 and 120 seconds.")
        if embedding_model is not None and (
            not isinstance(embedding_model, str) or not embedding_model.strip()
            or len(embedding_model) > 120
        ):
            raise ValueError("Embedding model must be non-empty text up to 120 characters.")
        self.base_url = base_url.strip().rstrip("/")
        self.model = model.strip()
        # Chat and embedding models are often different (e.g. Qwen + nomic-embed-text).
        self.embedding_model = embedding_model.strip() if embedding_model is not None else self.model
        self.timeout = timeout

    def is_available(self):
        """Return true only when the local server responds and the model is installed."""
        request = urllib.request.Request(
            self.base_url + "/api/tags",
            headers={"Accept": "application/json"},
            method="GET",
        )
        class RejectRedirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        try:
            opener = urllib.request.build_opener(RejectRedirects())
            with opener.open(request, timeout=min(self.timeout, 5)) as response:
                raw = response.read(500_001)
        except (urllib.error.URLError, TimeoutError, OSError):
            return False
        if len(raw) > 500_000:
            return False
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False
        models = body.get("models") if isinstance(body, dict) else None
        if not isinstance(models, list):
            return False
        installed_names = {
            item["name"] for item in models
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        }
        required_models = {self.model, self.embedding_model}
        return all(
            any(name == required or name.startswith(required + ":")
                for name in installed_names)
            for required in required_models
        )


    def generate_chat(self, *, messages, tools, tool_choice="auto", timeout_seconds=None):
        """Generate a role-preserving chat response with normalized tool proposals."""
        request_timeout = self.timeout
        if timeout_seconds is not None:
            if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 3600:
                raise ValueError("timeout_seconds must be between 0 and 3600 seconds.")
            request_timeout = min(request_timeout, float(timeout_seconds))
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
        if not isinstance(tools, (list, tuple)) or len(tools) > 32:
            raise ValueError("tools must contain at most 32 definitions.")
        if tool_choice not in ("auto", "none", "required"):
            raise ValueError("tool_choice is invalid.")
        if tool_choice == "required" and not tools:
            raise ValueError("At least one tool is required.")
        normalized_tools = []
        names = set()
        for item in tools:
            if not isinstance(item, dict) or set(item) != {"type", "function"} or item["type"] != "function":
                raise ValueError("Each tool must use the function-tool schema.")
            function = item["function"]
            if not isinstance(function, dict) or set(function) - {"name", "description", "parameters", "strict"}:
                raise ValueError("Function tool definition contains unsupported fields.")
            name, description, parameters = function.get("name"), function.get("description", ""), function.get("parameters")
            if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", name)
                    or name in names or not isinstance(description, str) or len(description) > 1024
                    or not isinstance(parameters, dict)
                    or len(json.dumps(parameters, separators=(",", ":"))) > 8_000):
                raise ValueError("Function tool definition is invalid.")
            names.add(name)
            normalized_tools.append({"type": "function", "function": {
                "name": name, "description": description, "parameters": parameters,
            }})
        payload_data = {"model": self.model, "messages": normalized_messages, "stream": False}
        if tool_choice != "none" and normalized_tools:
            payload_data["tools"] = normalized_tools
        payload = json.dumps(payload_data).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/api/chat", data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        class RejectRedirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        try:
            opener = urllib.request.build_opener(RejectRedirects())
            with opener.open(request, timeout=request_timeout) as response:
                raw = response.read(2_000_001)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError("Local Ollama chat request failed; redirects are not followed.") from exc
        if len(raw) > 2_000_000:
            raise RuntimeError("Ollama response exceeded the 2 MB limit.")
        try:
            body = json.loads(raw.decode("utf-8"))
            message = body["message"]
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise RuntimeError("Ollama returned an unsupported chat response.") from exc
        if not isinstance(message, dict):
            raise RuntimeError("Ollama returned an invalid chat message.")
        input_count, output_count = body.get("prompt_eval_count"), body.get("eval_count")
        normalized_usage = None
        if input_count is not None or output_count is not None:
            if any(type(value) is not int or not 0 <= value <= 10_000_000
                   for value in (input_count, output_count)):
                raise RuntimeError("Ollama returned invalid usage token counts.")
            normalized_usage = {"input_tokens": input_count, "output_tokens": output_count}
        content = message.get("content", "")
        calls = message.get("tool_calls", [])
        if not isinstance(content, str) or not isinstance(calls, list) or len(calls) > 5:
            raise RuntimeError("Ollama returned invalid chat content or tool calls.")
        normalized_calls = []
        for call in calls:
            try:
                function = call["function"]
                name, arguments = function["name"], function["arguments"]
            except (TypeError, KeyError) as exc:
                raise RuntimeError("Ollama returned malformed tool-call data.") from exc
            if not isinstance(name, str) or name not in names:
                raise RuntimeError("Ollama returned an unrecognized tool name.")
            if not isinstance(arguments, dict):
                raise RuntimeError("Ollama returned malformed tool arguments.")
            normalized_calls.append({"id": "ollama_" + str(len(normalized_calls) + 1),
                                     "name": name, "arguments": arguments})
        if tool_choice == "none" and normalized_calls:
            raise RuntimeError("Ollama returned tool calls when tool_choice was none.")
        if tool_choice == "required" and not normalized_calls:
            raise RuntimeError("Ollama did not return a required tool call.")
        envelope = {"tool_calls": normalized_calls}
        from core.structured_tool_protocol import parse_tool_calls
        try:
            parse_tool_calls(json.dumps(envelope, ensure_ascii=False))
        except ValueError as exc:
            raise RuntimeError("Ollama returned tool calls outside Yuki's protocol limits.") from exc
        result = {"text": content, "tool_calls": envelope, "finish_reason": "tool_calls" if calls else "stop"}
        if normalized_usage is not None:
            result["usage"] = normalized_usage
        return result


    def generate_chat_stream(self, *, messages, tools, tool_choice="auto", cancellation_requested=None, timeout_seconds=None):
        """Yield normalized text deltas from Ollama's newline-delimited JSON stream.

        Cancellation is cooperative: it is checked before connecting and after each
        bounded socket read. The configured request timeout still bounds a blocked read.
        """
        if cancellation_requested is not None and not callable(cancellation_requested):
            raise TypeError("cancellation_requested must be callable.")
        request_timeout = self.timeout
        if timeout_seconds is not None:
            if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 3600:
                raise ValueError("timeout_seconds must be between 0 and 3600 seconds.")
            request_timeout = min(request_timeout, float(timeout_seconds))
        if cancellation_requested is not None and cancellation_requested():
            return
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
        if not isinstance(tools, (list, tuple)) or len(tools) > 32:
            raise ValueError("tools must contain at most 32 definitions.")
        if tool_choice not in ("auto", "none", "required"):
            raise ValueError("tool_choice is invalid.")
        if tool_choice == "required" and not tools:
            raise ValueError("At least one tool is required.")
        normalized_tools = []
        names = set()
        for item in tools:
            if not isinstance(item, dict) or set(item) != {"type", "function"} or item["type"] != "function":
                raise ValueError("Each tool must use the function-tool schema.")
            function = item["function"]
            if not isinstance(function, dict) or set(function) - {"name", "description", "parameters", "strict"}:
                raise ValueError("Function tool definition contains unsupported fields.")
            name, description, parameters = function.get("name"), function.get("description", ""), function.get("parameters")
            if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", name)
                    or name in names or not isinstance(description, str) or len(description) > 1024
                    or not isinstance(parameters, dict)
                    or len(json.dumps(parameters, separators=(",", ":"))) > 8_000):
                raise ValueError("Function tool definition is invalid.")
            names.add(name)
            normalized_tools.append({"type": "function", "function": {
                "name": name, "description": description, "parameters": parameters,
            }})
        payload_data = {"model": self.model, "messages": normalized_messages, "stream": True}
        if tool_choice != "none" and normalized_tools:
            payload_data["tools"] = normalized_tools
        payload = json.dumps(payload_data).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/api/chat", data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/x-ndjson"},
            method="POST",
        )
        class RejectRedirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        text_parts = []
        text_size = 0
        normalized_calls = []
        total_bytes = 0
        done = False
        normalized_usage = None
        try:
            opener = urllib.request.build_opener(RejectRedirects())
            with opener.open(request, timeout=request_timeout) as response:
                while True:
                    line = response.readline(65_537)
                    if cancellation_requested is not None and cancellation_requested():
                        return
                    if not line:
                        break
                    total_bytes += len(line)
                    if len(line) > 65_536 or total_bytes > 2_000_000:
                        raise RuntimeError("Ollama stream exceeded the response limit.")
                    if not line.strip():
                        continue
                    try:
                        chunk = json.loads(line.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise RuntimeError("Ollama returned a malformed stream event.") from exc
                    if not isinstance(chunk, dict) or not isinstance(chunk.get("done"), bool):
                        raise RuntimeError("Ollama returned an invalid stream event.")
                    message = chunk.get("message", {})
                    if not isinstance(message, dict):
                        raise RuntimeError("Ollama returned an invalid streamed message.")
                    content = message.get("content", "")
                    if not isinstance(content, str):
                        raise RuntimeError("Ollama returned invalid streamed text.")
                    if content:
                        text_size += len(content)
                        if text_size > 24_000:
                            raise RuntimeError("Ollama stream exceeded the text limit.")
                        text_parts.append(content)
                        yield {"type": "text_delta", "text": content}
                    calls = message.get("tool_calls", [])
                    if not isinstance(calls, list) or len(normalized_calls) + len(calls) > 5:
                        raise RuntimeError("Ollama returned an invalid number of streamed tool calls.")
                    for call in calls:
                        try:
                            function = call["function"]
                            name, arguments = function["name"], function["arguments"]
                        except (TypeError, KeyError) as exc:
                            raise RuntimeError("Ollama returned malformed streamed tool-call data.") from exc
                        if not isinstance(name, str) or name not in names or not isinstance(arguments, dict):
                            raise RuntimeError("Ollama returned an unrecognized or malformed streamed tool call.")
                        normalized_calls.append({
                            "id": "ollama_" + str(len(normalized_calls) + 1),
                            "name": name, "arguments": arguments,
                        })
                    if chunk["done"]:
                        done = True
                        finish_reason = chunk.get("done_reason", "stop")
                        input_count = chunk.get("prompt_eval_count")
                        output_count = chunk.get("eval_count")
                        if input_count is not None or output_count is not None:
                            if any(type(value) is not int or not 0 <= value <= 10_000_000
                                   for value in (input_count, output_count)):
                                raise RuntimeError("Ollama stream returned invalid usage token counts.")
                            normalized_usage = {
                                "input_tokens": input_count, "output_tokens": output_count,
                            }
                        break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError("Local Ollama streaming request failed; redirects are not followed.") from exc
        if not done:
            raise RuntimeError("Ollama stream ended before its final done event.")
        if tool_choice == "none" and normalized_calls:
            raise RuntimeError("Ollama returned tool calls when tool_choice was none.")
        if tool_choice == "required" and not normalized_calls:
            raise RuntimeError("Ollama did not return a required tool call.")
        envelope = {"tool_calls": normalized_calls}
        from core.structured_tool_protocol import parse_tool_calls
        try:
            parse_tool_calls(json.dumps(envelope, ensure_ascii=False))
        except ValueError as exc:
            raise RuntimeError("Ollama returned tool calls outside Yuki's protocol limits.") from exc
        final_response = {
            "text": "".join(text_parts), "tool_calls": envelope,
            "finish_reason": finish_reason,
        }
        if normalized_usage is not None:
            final_response["usage"] = normalized_usage
        yield {"type": "response", "response": final_response}

    def probe(self) -> bool:
        """Verify the local Ollama endpoint and configured model without generating text."""
        return self.is_available()

    def generate(self, prompt: str) -> str:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Prompt must be non-empty text.")
        payload = json.dumps({
            "model": self.model,
            "prompt": prompt.strip()[:20000],
            "stream": False,
        }).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/api/generate",
            data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        class RejectRedirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        try:
            opener = urllib.request.build_opener(RejectRedirects())
            with opener.open(request, timeout=self.timeout) as response:
                raw = response.read(2_000_001)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError("Local Ollama request failed; redirects are not followed.") from exc
        if len(raw) > 2_000_000:
            raise RuntimeError("Ollama response exceeded the 2 MB limit.")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Ollama returned invalid JSON.") from exc
        text = body.get("response") if isinstance(body, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("Ollama returned no text response.")
        return text.strip()


    def generate_embeddings(self, *, inputs):
        """Return bounded local Ollama embeddings for one or more text inputs.

        Uses Ollama's /api/embed endpoint. It never falls back to a hosted
        provider, follows redirects, or accepts unbounded response payloads.
        """
        if not isinstance(inputs, (list, tuple)) or not 1 <= len(inputs) <= 64:
            raise ValueError("inputs must contain between 1 and 64 text values.")
        normalized = []
        total_chars = 0
        for value in inputs:
            if not isinstance(value, str) or not value.strip() or len(value) > 8000:
                raise ValueError("Each embedding input must be non-empty text up to 8000 characters.")
            total_chars += len(value)
            if total_chars > 100_000:
                raise ValueError("Embedding inputs exceed the total size limit.")
            normalized.append(value)
        payload = json.dumps({
            "model": self.embedding_model, "input": normalized,
        }).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/api/embed", data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )

        class RejectRedirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        try:
            opener = urllib.request.build_opener(RejectRedirects())
            with opener.open(request, timeout=self.timeout) as response:
                raw = response.read(2_000_001)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError("Local Ollama embedding request failed; redirects are not followed.") from exc
        if len(raw) > 2_000_000:
            raise RuntimeError("Ollama embedding response exceeded the 2 MB limit.")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Ollama returned invalid embedding JSON.") from exc
        vectors = body.get("embeddings") if isinstance(body, dict) else None
        if not isinstance(vectors, list) or len(vectors) != len(normalized):
            raise RuntimeError("Ollama returned an invalid number of embeddings.")
        dimensions = None
        result = []
        import math
        for vector in vectors:
            if not isinstance(vector, list) or not 1 <= len(vector) <= 16_384:
                raise RuntimeError("Ollama returned an invalid embedding vector.")
            if dimensions is None:
                dimensions = len(vector)
            if len(vector) != dimensions:
                raise RuntimeError("Ollama returned inconsistent embedding dimensions.")
            if any(isinstance(value, bool) or not isinstance(value, (int, float))
                   or not math.isfinite(value) for value in vector):
                raise RuntimeError("Ollama returned non-finite embedding values.")
            result.append([float(value) for value in vector])
        return result
