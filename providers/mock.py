from .base import BaseProvider


class MockProvider(BaseProvider):
    supports_concurrent_calls = True
    """Predictable local test provider; never calls an AI service."""

    def probe(self) -> bool:
        """Test-only provider probe."""
        return True

    def generate(self, prompt: str) -> str:
        if not isinstance(prompt, str) or not prompt.strip():
            return "Mock provider: Please provide a prompt."
        return f"Mock provider received your prompt: {prompt.strip()}"

    def is_available(self) -> bool:
        return True
