# Paired device credential custody

## Scope

The paired-device heartbeat client stores its bearer credential only in a native operating-system credential manager. Supported backends are Windows Credential Manager, macOS Keychain and Linux Secret Service. Automatic keyring backend selection, plaintext files, configuration values, command-line token arguments and environment-variable token fallback are not supported.

## Import a pairing token

After the authenticated owner pairing flow returns the device ID and one-time bearer token, import the token interactively:

    yuki device-credentials store --device-id DEVICE_ID

The token is read through a hidden prompt and stored under a service name and a hashed owner/device account identifier. The token is never printed. Replacing an existing credential requires --replace plus interactive confirmation.

Run the heartbeat client using the stored credential:

    YUKI_DEVICE_ENDPOINT=https://your-yuki-host.example
    yuki device-agent --device-id DEVICE_ID

The endpoint is not a credential. The sequence file remains separate and contains only a monotonic sequence counter.

Remove a credential explicitly:

    yuki device-credentials remove --device-id DEVICE_ID

The command requires typing DELETE. Removing a local credential does not revoke the server-side paired device; use the authenticated owner device-revocation API for that.

## Security and deployment limits

- The local owner scope comes from Yuki's private local-owner identity; raw owner and device identifiers are hashed before becoming the OS-vault account name.
- Backend selection is explicit for the current OS. Fail, file and unrecognized backends are rejected.
- Read/write/delete errors are reduced to stable non-secret error codes.
- The bearer token is present in process memory while the client makes its HTTPS request. The client must use a trusted TLS endpoint; public deployments also need reverse-proxy and monitoring controls.
- Linux Secret Service requires a running, unlocked user session and a working D-Bus Secret Service provider. Headless systems without that service fail closed.
- OS credential stores are not a substitute for server-side revocation, backup/recovery, device lifecycle management or independent security review.

## Validation

Unit tests cover owner/device isolation, unsupported backend rejection, token and device-ID validation, duplicate replacement confirmation, verified deletion and sanitized backend failures. Exact-head CI must validate native integration on Windows, macOS and Linux runners before production acceptance.
