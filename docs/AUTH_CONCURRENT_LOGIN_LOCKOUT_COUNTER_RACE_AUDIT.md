# Concurrent Login Failures Can Lose Lockout Counter Increments

**Severity:** Medium (P2)  
**Area:** Built-in authentication / online password-guessing resistance  
**Affected code:** `core/auth.py::BuiltInAuthService.authenticate`  
**Status:** Source-confirmed read/modify/write race; no concurrent reproduction or tests run.

## Summary

Failed-login accounting is implemented as a read/modify/write sequence. The account row is read first, PBKDF2 is performed, and then the code writes a locally computed counter:

```python
row = db.execute(
    "SELECT * FROM auth_users WHERE username=? COLLATE NOCASE",
    (username,),
).fetchone()
...
candidate = hashlib.pbkdf2_hmac(...)
if not hmac.compare_digest(candidate, row["password_hash"]):
    failures = (0 if lockout_expired else row["failed_logins"]) + 1
    locked_until = ... if failures >= self.max_failed_logins else None
    db.execute(
        "UPDATE auth_users SET failed_logins=?,locked_until=? WHERE user_id=?",
        (failures, locked_until, row["user_id"]),
    )
```

The connection helper does not begin an explicit transaction before the SELECT, and the expensive KDF occurs between the SELECT and UPDATE. With SQLite's default transaction behavior, concurrent requests can all read the same prior failure count before any one of them writes. Their later UPDATE statements then overwrite one another with the same incremented value.

## Impact

Parallel invalid login attempts against one account can undercount failures and delay or prevent the configured account lockout from activating at the expected threshold. This weakens the account-level online guessing control. It does not directly bypass password verification; a correct password is still required to create a session.

## Recommended remediation

Make failure accounting an atomic database operation based on the current stored value, not the stale value read before PBKDF2. Options include:

- Perform a conditional SQL increment in a short write transaction, using the current database value and a lockout threshold in the statement; or
- Acquire a per-account serialization lock spanning the read, KDF, and update, with a process-safe/database-level strategy if multiple processes can authenticate against the same file.

Avoid holding a global SQLite write lock across PBKDF2, which could serialize all users and create a separate denial-of-service bottleneck. Ensure lockout-expiry reset and successful-login counter reset have defined concurrency semantics as well.

Add a deterministic concurrency test using a barrier around the KDF so multiple wrong-password attempts read the same initial state, then verify that the final failure count and lockout state reflect every attempt (or that excess attempts are rejected after the threshold).

## Scope and confidence

The stale read/modify/write window is directly visible in the source and follows from the absence of an explicit transaction or per-account serialization around it. The exact number of lost increments depends on scheduling. The default web launcher binds to loopback; exposure to remote attackers depends on deployment behind a secured proxy. No tests or CI were run in this audit pass.
