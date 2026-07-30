"""Runtime-only credential access for external applicant accounts.

Credential values must never be sent to an LLM, printed, or included in an
application audit. This module exposes only the credential selected for a
specific provider/host.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


@dataclass(repr=False)
class AccountCredential:
    email: str
    password: str


class AccountCredentialStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        with self.path.open("r", encoding="utf-8") as stream:
            payload = json.load(stream)
        if not isinstance(payload, dict):
            raise ValueError("Account credentials file must contain a JSON object.")
        self._payload = payload

    @staticmethod
    def _credential(value) -> AccountCredential | None:
        if not isinstance(value, dict):
            return None
        email = str(
            value.get("email")
            or value.get("mail")
            or value.get("username")
            or ""
        ).strip()
        password = str(value.get("password") or "")
        if not email or not password:
            return None
        # Ignore untouched values from job_accounts.example.json so a populated
        # default credential can correctly take precedence over placeholders.
        if (
            email.lower().endswith("@example.com")
            or email.lower().startswith("your-")
            or password.lower().startswith("your-")
        ):
            return None
        return AccountCredential(email=email, password=password)

    def get(self, provider: str, url: str) -> AccountCredential | None:
        hostname = (urlparse(url).hostname or "").lower()
        hosts = self._payload.get("hosts") or {}
        providers = self._payload.get("providers") or {}

        # Most specific first: exact ATS tenant, then provider, then default.
        value = hosts.get(hostname)
        credential = self._credential(value)
        if credential:
            return credential

        credential = self._credential(providers.get(str(provider).lower()))
        if credential:
            return credential

        return self._credential(self._payload.get("default"))


def password_policy_gaps(password: str) -> list[str]:
    """Return generic Workday-compatible password requirements not satisfied."""
    value = str(password or "")
    gaps = []
    if len(value) < 8:
        gaps.append("at least 8 characters")
    if not any(char.islower() for char in value):
        gaps.append("a lowercase letter")
    if not any(char.isupper() for char in value):
        gaps.append("an uppercase letter")
    if not any(char.isdigit() for char in value):
        gaps.append("a number")
    if not any(not char.isalnum() for char in value):
        gaps.append("a special character")
    return gaps
