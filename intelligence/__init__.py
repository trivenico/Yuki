"""Model-independent intelligence foundations for Yuki.

The package contains measurable capability assessment and policy helpers. It
does not claim or attempt to certify AGI or ASI.
"""
from intelligence.benchmark_catalog import build_capability_benchmark_catalog
from intelligence.status import build_intelligence_status

__all__ = ["build_capability_benchmark_catalog", "build_intelligence_status"]
