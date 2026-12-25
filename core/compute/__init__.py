"""Optional compute backends with a dependency-free Python baseline."""

from core.compute.backend import SimilarityBackend, SimilarityResult
from core.compute.python_backend import PythonSimilarityBackend

__all__ = ["SimilarityBackend", "SimilarityResult", "PythonSimilarityBackend"]
