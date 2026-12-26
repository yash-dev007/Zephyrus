# Vault

**What this covers:** the Bitwarden/Vaultwarden CLI integration for storing and unlocking a vault session.
**Who it is for:** admins configuring the vault and developers changing vault routes.

## What the vault does

The vault integration uses the Bitwarden CLI (`bw`) to connect to a Vaultwarden or Bitwarden server. It stores the server URL, email, and unlocked session key in `data/vault.json` with restrictive permissions on POSIX. The session key is passed to `bw` through the `BW_SESSION` environment variable; master passwords are sent on stdin, not argv, so they are not visible in process arguments.

The vault is admin-only. The agent can use the vault tool (`src/tools/vault.py`) when permitted.

## Endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/vault/config` | Read config (no secrets), unlock state, and whether `bw` is installed. |
| `POST /api/vault/config` | Save server URL and email; runs `bw config server`. |
| `POST /api/vault/login` | Log in with email and master password. |
| `POST /api/vault/unlock` | Unlock and save the session key. |
| `POST /api/vault/lock` | Clear the session key and lock `bw`. |
| `POST /api/vault/logout` | Log out of `bw` and clear session/email. |

## Requirements

- Install the Bitwarden CLI (`bw`) on the Zephyrus host or container. The route checks PATH and common npm-global locations.
- Use a Vaultwarden or Bitwarden account. If 2FA is enabled, the login flow may require an unlocked session or manual login.
- Keep `data/vault.json` private; it contains the session key.

## Related pages

- [Security](../security/README.md)
- [Configuration](../operations/configuration.md)
- [Endpoint reference](../api/endpoints.md)
