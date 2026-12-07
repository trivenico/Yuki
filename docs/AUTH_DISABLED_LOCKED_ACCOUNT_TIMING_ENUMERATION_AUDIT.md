# Authentication Timing Distinguishes Disabled and Locked Accounts

**Severity:** Low (P3)  
**Area:** Authentication / account enumeration  
**Affected code:** `core/auth.py::BuiltInAuthService.authenticate`  
**Status:** Source-confirmed timing discrepancy; not empirically benchmarked in this pass.

## Summary

The authentication service performs a dummy PBKDF2 derivation when a username does not exist:

```python
if row is None:
    hashlib.pbkdf2_hmac(
        "sha256", (password or "invalid").encode("utf-8"),
        b"yuki-auth-dummy-salt", self.password_iterations
    )
    invalid = True
elif row["disabled"]:
    invalid = True
...
if locked:
    invalid = True
else:
    candidate = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"),
        row["password_salt"], row["password_iterations"]
    )
```

Disabled accounts and accounts whose lockout has not expired skip the expensive password derivation. All cases eventually raise the same `AuthenticationError`, and the API returns the same generic `invalid_credentials` response, but their processing costs differ materially.

## Impact

A caller able to make repeated login requests can use response-time differences to distinguish nonexistent usernames from usernames belonging to disabled or currently locked accounts. This weakens the service's explicit account-enumeration resistance and can disclose account lifecycle state.

The issue does not bypass authentication, disclose password hashes, or reveal the password. The default web launcher binds to loopback, which limits remote exposure unless an operator places it behind a separately secured private reverse proxy.

## Recommended remediation

Perform a password-cost-equivalent dummy derivation for disabled and actively locked accounts before returning the generic failure. Use a fixed dummy salt and the configured iteration count, and ensure malformed or stale lockout metadata also follows a consistent failure path. Keep the external error response generic.

Consider adding a regression test around a derivation hook or mock to assert that nonexistent, disabled, and locked-account failures all perform equivalent KDF work. Timing benchmarks can supplement, but should not be the only test because scheduler and machine load introduce noise.

## Scope and confidence

The control-flow discrepancy is directly visible in the implementation. The practical timing signal has not been measured under a deployed server, so exposure depends on request access and runtime conditions. No tests or CI were run in this audit pass.
