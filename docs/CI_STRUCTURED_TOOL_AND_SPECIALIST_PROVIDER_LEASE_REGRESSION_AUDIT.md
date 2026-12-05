# CI Regression Triage: Structured Tool Parser and Specialist Provider Leases

## Scope

Reviewed failed GitHub Actions jobs on PR #1346 at head `541cae5eefd865c524c033723ddc41ebd07d75da`, inspected the relevant source and test fixtures, and applied fixes on the PR branch.

## Finding 1: malformed Python source in structured tool parser

The `json.loads()` call in `core/structured_tool_protocol.py` contained literal backslash-n sequences in executable Python source instead of actual line breaks. Importing the module raised `SyntaxError: unexpected character after line continuation character`.

This broke the installed CLI smoke checks on Windows and ARM Linux, and native runner protocol test jobs that import the package.

### Fix

Replaced the literal escape sequences with valid Python line breaks. Re-fetched the committed file and verified the source now contains a normal multi-line `json.loads()` call.

## Finding 2: specialist worker expected a provider manager API that production manager did not expose

`automation/specialist_worker.py::build_handlers_from_provider_manager()` required `create_selected_adapter()` and `lease_adapter()`. The production `ProviderRuntimeManager` only exposed `lease_provider()`, so production composition could not satisfy the specialist worker contract.

The specialist worker CI job also failed because routed-provider test doubles did not implement the newly required adapter lease method. As a result, those tests failed before reaching their intended routing and cleanup assertions.

### Fix

- Added `create_selected_adapter()` to return the current manager-owned provider while rejecting a closed/closing manager.
- Added `lease_adapter(provider)` to pin a specific current or retired provider, reject foreign providers, and ensure manager shutdown cannot close a provider while a specialist operation is using it.
- Updated all routed manager test doubles to implement the request-scoped lease contract.
- Added tests for current/retired provider leasing, shutdown protection, and foreign-provider rejection.

## Commits pushed

- `66cb2f2cead87ef378099ce90728ca17d4f4ac1a` — parser syntax repair
- `bb925483c5df0573fb443bdb7eb3fd122a72d0c3` — provider manager lease API
- `c7bc2f2d337e569469158369b27a5a4965e26e1f` — specialist worker test fixture alignment
- `5824b1ef21d9ac950ef10cb3a8ed550a58926c99` — provider lease lifecycle tests

## Validation status

The failing job logs at the prior head confirmed the parser syntax error and specialist manager contract failures. The fixes have been committed and re-read from the PR branch. New checks for the latest head were queued at the time of this report; no passing result is claimed. No local test suite was executed during this pass.
