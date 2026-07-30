"""Shared policy and result types for applications hosted outside LinkedIn."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


KNOWN_ATS_HOSTS = {
    "apple": ("jobs.apple.com", "idmsa.apple.com"),
    "greenhouse": ("greenhouse.io", "greenhouse.com"),
    "lever": ("lever.co",),
    "ashby": ("ashbyhq.com",),
    "workday": ("myworkdayjobs.com", "workday.com"),
    "smartrecruiters": ("smartrecruiters.com",),
    "comeet": ("comeet.com",),
    "workable": ("workable.com",),
    "recruitee": ("recruitee.com",),
    "teamtailor": ("teamtailor.com",),
    "icims": ("icims.com",),
    "bamboohr": ("bamboohr.com",),
}

DEFAULT_SUPPORTED_PROVIDERS = tuple(KNOWN_ATS_HOSTS)
VALID_SUBMIT_MODES = {"review", "automatic"}


def detect_ats_provider(url: str) -> str:
    """Return a stable provider name for a hosted application URL."""
    try:
        hostname = (urlparse(url).hostname or "").lower()
    except ValueError:
        return "generic"
    for provider, host_suffixes in KNOWN_ATS_HOSTS.items():
        if any(
            hostname == suffix or hostname.endswith(f".{suffix}")
            for suffix in host_suffixes
        ):
            return provider
    return "generic"


def normalize_submit_mode(value: object) -> str:
    mode = str(value or "review").strip().lower()
    if mode not in VALID_SUBMIT_MODES:
        return "review"
    return mode


def safe_filename(value: str, fallback: str = "application") -> str:
    cleaned = "".join(
        char if char.isalnum() or char in {"-", "_"} else "-"
        for char in str(value or "").strip()
    )
    cleaned = "-".join(part for part in cleaned.split("-") if part)
    return (cleaned[:100] or fallback).lower()


@dataclass
class ExternalApplyOutcome:
    status: str
    provider: str
    apply_url: str
    reason: str = ""
    missing_fields: list[str] = field(default_factory=list)
    screenshot_path: str = ""

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "provider": self.provider,
            "apply_url": self.apply_url,
            "reason": self.reason,
            "missing_fields": list(self.missing_fields),
            "screenshot_path": self.screenshot_path,
        }


def review_screenshot_path(
    output_dir: str | Path,
    job_id: object,
    provider: str,
) -> Path:
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stem = safe_filename(str(job_id or "job"))
    return directory / f"{stem}_{safe_filename(provider)}_review.png"
