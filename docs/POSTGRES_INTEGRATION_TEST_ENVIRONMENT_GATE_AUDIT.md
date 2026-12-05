# PostgreSQL Integration Test Environment Gate Audit

**Severity:** Medium (P2, CI reliability)  
**Area:** PostgreSQL pool/store integration tests  
**Status:** Fixed

## Finding

`tests/test_conversation_store_factory.py::test_postgres_store_conversation_generation_and_lease_contract` constructed a real `PostgresConversationStore` using `os.environ["YUKI_TEST_POSTGRES_URL"]` but did not have the skip guard used by the neighboring PostgreSQL integration test.

The repository's standard `.github/workflows/tests.yml` unit-test job installs dependencies and runs `python -m unittest discover -s tests -v`; it does not configure `YUKI_TEST_POSTGRES_URL`. On ordinary CI runners without a dedicated PostgreSQL service/secret, this test therefore fails with `KeyError` before reaching its integration assertions.

## Remediation

Added the same `unittest.skipUnless(os.environ.get("YUKI_TEST_POSTGRES_URL"), ...)` guard used by the other PostgreSQL integration test. The integration contract still runs when an explicit test DSN is provided, while default CI correctly skips it when no database is configured.

## Pool lifecycle review

The store's ordinary checkout path uses `with self.pool.connection()`, which returns checked-out connections to the pool after each operation. Pool acquisition also has a configured timeout. This pass did not establish a separate ordinary-operation connection leak or an unbounded checkout wait.

## Validation limits

The test guard and report were pushed; tests were not executed locally in this pass. CI must confirm the behavior on the updated branch. No live PostgreSQL database was used.
