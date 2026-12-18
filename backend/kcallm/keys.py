"""API keys for machine access: chat assistants (through MCP) and phone widgets.

People reach the private app through Google sign-in (oauth2-proxy). Machines skip that
proxy only when they present a key: Caddy sends those requests straight to the app, so
every presented key must be valid here. Requests without a key are trusted as before,
because only the proxy (or a local client) can reach the app without one.

The server is configured with SHA-256 digests only, never the keys themselves:
KCALLM_API_KEYS="claude:write:<hex digest>,widget:summary:<hex digest>". Generate keys with
scripts/new-api-key.sh, which keeps the key on the client and prints the digest entry.

- `write` keys may read and log food. They cannot restore backups, export everything or
  change AI provider settings.
- `read` keys may only read.
- `summary` keys may only read the daily summary (`GET /api/summary`), for phone widgets.
- A key in the `?key=` query string (for widgets that cannot send headers) only ever reads
  the summary, whatever its scope: query strings end up in logs and history far more easily
  than headers.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass

SCOPES = ("summary", "read", "write")
SUMMARY_PATH = "/api/summary"
# Too broad for an assistant's key: they replace or reveal the whole database, or touch
# provider credentials. These stay behind Google sign-in.
KEY_BLOCKED_PATHS = ("/api/restore", "/api/export", "/api/ai")


@dataclass(frozen=True)
class ApiKey:
    name: str
    scope: str
    digest: str


def digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def load_keys(raw: str) -> list[ApiKey]:
    """Parse KCALLM_API_KEYS; refuse to start on a malformed entry rather than ignore it."""
    keys = []
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        name, scope, hexdigest = (entry.split(":") + ["", "", ""])[:3]
        if (
            not re.fullmatch(r"[a-z0-9_-]{1,32}", name)
            or scope not in SCOPES
            or not re.fullmatch(r"[0-9a-f]{64}", hexdigest)
            or entry.count(":") != 2
        ):
            raise ValueError(
                "KCALLM_API_KEYS entries must look like name:summary|read|write:<sha256 hex>."
            )
        keys.append(ApiKey(name, scope, hexdigest))
    return keys


def find_key(keys: list[ApiKey], presented: str) -> ApiKey | None:
    presented_digest = digest(presented)
    found = None
    for key in keys:  # Compare against every key so timing reveals nothing.
        if hmac.compare_digest(key.digest, presented_digest):
            found = key
    return found


def permits(key: ApiKey, method: str, path: str, *, in_query: bool) -> bool:
    if in_query or key.scope == "summary":
        return method in {"GET", "HEAD"} and path == SUMMARY_PATH
    if not path.startswith("/api/"):
        return False
    if any(path == blocked or path.startswith(blocked + "/") for blocked in KEY_BLOCKED_PATHS):
        return False
    if key.scope == "read":
        return method in {"GET", "HEAD"}
    return True
