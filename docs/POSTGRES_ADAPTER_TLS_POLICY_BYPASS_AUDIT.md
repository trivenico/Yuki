# PostgreSQL Adapter TLS Policy Bypass Audit

**Severity:** Medium (P2) — database transport confidentiality/integrity  
**Status:** Fixed on the PR branch; regression coverage added  
**Affected component:** `core/postgres_conversation_store.py`

## Finding

The configuration loader rejects remote PostgreSQL URLs unless they explicitly select `sslmode=require`, `verify-ca`, or `verify-full`. However, `PostgresConversationStore` is a directly importable public class and its constructor previously validated only the URL scheme and hostname before passing the URL to psycopg's connection pool.

A caller constructing the store directly could therefore bypass the configuration-layer TLS policy. libpq's default `sslmode=prefer` does not require TLS and does not authenticate the server certificate, leaving transport protection dependent on server negotiation and configuration rather than the application's stated remote-database policy.

The adapter's own documentation describes the PostgreSQL backend as a production storage option and the phase documentation explicitly requires TLS for remote endpoints. The enforcement therefore belongs at the adapter boundary, not only in one configuration entry point.

## Remediation pushed

The constructor now validates:
- PostgreSQL URL scheme, host, username, password, and port syntax;
- explicit TLS mode for non-loopback hosts (`require`, `verify-ca`, or `verify-full`);
- rejection of duplicate `sslmode` query parameters, avoiding ambiguous policy parsing;
- loopback-only exemption for local development connections.

Regression tests cover missing TLS, disabled TLS, duplicate TLS options, valid `verify-full`, localhost, and IPv6 loopback.

## Validation status

The code and tests were committed to the PR branch. GitHub Actions must complete before the change is considered CI-verified. No live PostgreSQL server was contacted during this audit.
