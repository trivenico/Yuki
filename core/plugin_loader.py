"""Fail-closed compatibility shim for the retired in-process plugin loader.

Importing a plugin executes arbitrary Python with Yuki's privileges. The legacy
loader has no manifest-bound code digest verification or process isolation, so
it is intentionally unable to import modules. Use a future isolated, reviewed
plugin runtime instead.
"""
from __future__ import annotations


class PluginLoader:
    def __init__(self, package_name="skills", *, trusted_modules=None, enabled=False):
        self.package_name = package_name
        self.trusted_modules = None if trusted_modules is None else frozenset(trusted_modules)
        self.enabled = bool(enabled)
        self.last_report = {"loaded": [], "skipped": [], "failed": []}

    def discover(self):
        report = {"loaded": [], "skipped": [], "failed": []}
        if not self.enabled:
            report["skipped"].append({
                "module": "*",
                "reason": "plugin discovery disabled",
            })
        else:
            report["failed"].append({
                "module": "*",
                "error": "plugin_execution_disabled_requires_isolated_approval_runtime",
            })
        self.last_report = report
        return report
