# PostgreSQL Pool Startup Interruption Cleanup Audit

**Severity:** Low (P3)  
**Area:** PostgreSQL connection-pool lifecycle  
**Status:** Fixed

## Finding

`PostgresConversationStore.__init__` opened a psycopg `ConnectionPool`, waited for its minimum connections, and initialized the schema inside a `try` block that caught only `Exception`. Python process-control exceptions such as `KeyboardInterrupt` and `SystemExit` derive directly from `BaseException`, so an interruption during pool wait or schema initialization bypassed cleanup. A partially constructed store could therefore leave pool worker resources alive.

## Remediation

The constructor now catches `BaseException` solely to guarantee cleanup. It attempts to close the pool, suppresses any cleanup exception, and re-raises the original startup failure unchanged. This avoids masking the initiating exception while covering normal errors and process-control interruptions.

## Regression coverage

- Simulate `KeyboardInterrupt` during schema initialization and assert that the pool is closed.
- Simulate a schema initialization error plus a pool-close error and assert that the original startup exception remains the one raised.

## Validation limits

The regression tests were added but not executed in this audit pass. No live PostgreSQL instance was used. CI results must be checked independently before treating this change as verified at runtime.
