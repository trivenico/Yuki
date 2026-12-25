"""Consent-aware, content-minimizing learning primitives for Yuki.

This package provides bounded learning ledgers and an owner-scoped service.
The service accepts an owner identity from its trusted caller; it does not
authenticate callers or expose an HTTP API. Application runtimes must derive
owner identity from an authenticated principal and enforce explicit consent.
"""
