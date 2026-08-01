"""Evaluate one LinkedIn job URL through the bot's production CV pipeline."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

import yaml

from cv_generator import TailoredCVGenerator
from scraper import LinkedInScraper
from telegram_bot import TelegramNotifier


def resolve_path(config_path: Path, value: str | None) -> Path | None:
    if not value:
        return None
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (config_path.parent / path).resolve()


def make_console_unicode_safe():
    """Prevent LinkedIn's Unicode metadata from crashing Windows output."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(errors="replace")


def job_id_from_url(url: str) -> str:
    match = re.search(r"/jobs/view/(\d+)", url)
    if not match:
        raise ValueError("LinkedIn URL must contain /jobs/view/<numeric-id>")
    return match.group(1)


def job_cache_path(config_path: Path, tailoring: dict, url: str) -> Path:
    configured = tailoring.get("job_cache_dir") or "output/job_cache"
    cache_dir = resolve_path(config_path, configured)
    return cache_dir / f"{job_id_from_url(url)}.json"


def load_cached_job(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        job = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(job, dict) or len(str(job.get("description") or "")) < 100:
        return None
    return job


def analysis_for_telegram(fit: dict) -> dict:
    labels = {
        "strong_match": "Strong Match",
        "good_match": "Good Match",
        "stretch": "Stretch Match",
        "poor_match": "Poor Match",
    }
    return {
        "fit_score": fit["fit_score"],
        "status": labels.get(fit["verdict"], "Fit Analyzed"),
        "reasoning": fit["rationale"],
        "strengths": fit["matching_strengths"],
        "missing_hard": ", ".join(fit["hard_gaps"]),
        "fixable": ", ".join(fit["fixable_gaps"]),
        "tweak_guide": (
            "The attached CV was tailored from the verified master career document."
        ),
    }


def print_report(job: dict, fit: dict, pdf_path: Path):
    verdict = fit["verdict"].replace("_", " ").title()
    print("")
    print("=" * 72)
    print(f"{job['title']} @ {job['company']}")
    print(f"FIT: {fit['fit_score']}/10 - {verdict}")
    print("=" * 72)
    print(fit["rationale"])
    print("")
    print("MATCHING STRENGTHS")
    for item in fit["matching_strengths"]:
        print(f"- {item}")
    print("")
    print("FIXABLE GAPS")
    if fit["fixable_gaps"]:
        for item in fit["fixable_gaps"]:
            print(f"- {item}")
    else:
        print("- None identified")
    print("")
    print("HARD GAPS")
    if fit["hard_gaps"]:
        for item in fit["hard_gaps"]:
            print(f"- {item}")
    else:
        print("- None identified")
    print("")
    print(f"TAILORED CV: {pdf_path}")


async def evaluate(
    url: str,
    config_path: Path,
    send_telegram: bool,
    *,
    refresh: bool = False,
):
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    tailoring = config.get("cv_tailoring") or {}
    secrets_path = config_path.parent / "secrets.json"
    secrets = json.loads(secrets_path.read_text(encoding="utf-8"))

    cache_path = job_cache_path(config_path, tailoring, url)
    job = None if refresh else load_cached_job(cache_path)
    if job:
        print(f"[Evaluate] Using cached job description: {cache_path}")
    else:
        scraper = LinkedInScraper(
            secrets.get("LINKEDIN_EMAIL"), secrets.get("LINKEDIN_PASSWORD")
        )
        print(f"[Evaluate] Fetching LinkedIn job once for cache: {url}")
        job = await scraper.fetch_job_details(url)
    print(
        f"[Evaluate] Found: {job['title']} @ {job['company']} "
        f"({len(job['description'])} description characters)"
    )

    personal_info = dict(config.get("personal_info") or {})
    if not personal_info.get("email"):
        personal_info["email"] = secrets.get("LINKEDIN_EMAIL", "")

    # Cost-saving mode: tailor=false skips all OpenAI calls and uses the base CV.
    if not tailoring.get("tailor", True):
        base_cv = resolve_path(
            config_path, tailoring.get("base_cv_path") or config.get("cv_path")
        )
        print(f"[Evaluate] tailor=false — no OpenAI call. Base CV: {base_cv}")
        print("")
        print("=" * 72)
        print(f"{job['title']} @ {job['company']}")
        print("FIT: (not scored — tailoring disabled)")
        print("=" * 72)
        print(f"BASE CV: {base_cv}")
        if send_telegram:
            notifier = TelegramNotifier(
                secrets["TELEGRAM_BOT_TOKEN"], secrets["TELEGRAM_CHAT_ID"]
            )
            await notifier.send_job_notification(job)
            if base_cv and base_cv.is_file():
                await notifier.send_document(
                    base_cv,
                    caption=f"Base CV: {job['title']} @ {job['company']}",
                )
        return

    generator = TailoredCVGenerator(
        career_document_path=resolve_path(
            config_path, tailoring.get("career_document_path")
        ),
        base_cv_path=resolve_path(
            config_path, tailoring.get("base_cv_path") or config.get("cv_path")
        ),
        output_dir=resolve_path(
            config_path, tailoring.get("output_dir") or "output/cvs"
        ),
        model_name=tailoring.get("model_name") or "gpt-5.6-sol",
        api_key_path=resolve_path(config_path, tailoring.get("api_key_path")),
        reasoning_effort=tailoring.get("reasoning_effort", "high"),
        personal_info=personal_info,
        max_pages=tailoring.get("max_pages", 1),
        canonical_workstreams=tailoring.get("canonical_workstreams"),
        canonical_projects=tailoring.get("canonical_projects"),
        preserved_workstream_bodies=tailoring.get(
            "preserved_workstream_bodies"
        ),
        preserved_projects=tailoring.get("preserved_projects"),
        required_publication_title=tailoring.get(
            "required_publication_title"
        ),
        max_edit_cycles=tailoring.get("max_edit_cycles", 10),
        job_cache_dir=resolve_path(
            config_path, tailoring.get("job_cache_dir") or "output/job_cache"
        ),
        baseline_cv_json_path=resolve_path(
            config_path,
            tailoring.get("baseline_cv_json_path") or "cv_baseline.json",
        ),
        fixed_typography=tailoring.get("fixed_typography", False),
    )
    print(
        f"[Evaluate] Running {generator.model_name} "
        f"(reasoning={generator.reasoning_effort})..."
    )
    result = await asyncio.to_thread(generator.generate_for_job, job)
    print_report(job, result.fit_analysis, result.pdf_path)

    if send_telegram:
        notifier = TelegramNotifier(
            secrets["TELEGRAM_BOT_TOKEN"], secrets["TELEGRAM_CHAT_ID"]
        )
        await notifier.send_job_notification(
            job, analysis=analysis_for_telegram(result.fit_analysis)
        )
        await notifier.send_document(
            result.pdf_path,
            caption=f"Tailored CV: {job['title']} @ {job['company']}",
        )


def main() -> int:
    make_console_unicode_safe()
    parser = argparse.ArgumentParser(
        description=(
            "Fetch one LinkedIn posting, analyze CV fit with GPT-5.6 Sol, "
            "and create the tailored PDF. This command never applies to the job."
        )
    )
    parser.add_argument("url", help="LinkedIn /jobs/view/<id>/ URL")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Refresh the local job-description cache from LinkedIn",
    )
    parser.add_argument(
        "--telegram",
        action="store_true",
        help="Also send the fit report and tailored PDF to Telegram",
    )
    args = parser.parse_args()
    asyncio.run(
        evaluate(
            args.url,
            Path(args.config).expanduser().resolve(),
            args.telegram,
            refresh=args.refresh,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
