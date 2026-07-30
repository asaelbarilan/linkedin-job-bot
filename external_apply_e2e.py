"""Run the bot's real external-application flow against specific LinkedIn jobs.

The default mode fills and validates every application but stops before the
final submit click. Pass --submit only when actual applications are intended.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path

import yaml

from analyzer import JobAnalyzer
from scraper import LinkedInScraper


def _load_json(path: str | Path) -> dict:
    with Path(path).open("r", encoding="utf-8") as stream:
        return json.load(stream)


def _load_config(path: str | Path) -> dict:
    with Path(path).open("r", encoding="utf-8") as stream:
        return yaml.safe_load(stream) or {}


def _job_stub(url: str) -> dict:
    match = re.search(r"/jobs/view/(\d+)", url)
    if not match:
        raise ValueError(f"Invalid LinkedIn job URL: {url}")
    job_id = match.group(1)
    return {
        "id": job_id,
        "title": f"LinkedIn job {job_id}",
        "company": "External employer",
        "link": url,
        "source": "linkedin",
        "easy_apply": False,
    }


async def run_e2e(args) -> dict:
    config = _load_config(args.config)
    secrets = _load_json(args.secrets)
    llm_config = config.get("llm_settings") or {}
    model_name = (
        args.model
        or llm_config.get("model_name")
        or "gpt-oss:20b"
    )
    vision_model = (
        args.vision_model
        or llm_config.get("vision_model")
        or "qwen3-vl:8b"
    )

    cv_path = args.cv or config.get("cv_path")
    if not cv_path or not Path(cv_path).is_file():
        raise FileNotFoundError(f"CV not found: {cv_path}")

    # This E2E intentionally uses the requested local model for every unknown
    # question, rather than the normal small/large model split.
    analyzer = JobAnalyzer(
        model_name=model_name,
        large_model=model_name,
        vision_model=vision_model,
        cv_path=cv_path,
    )
    scraper = LinkedInScraper(
        secrets.get("LINKEDIN_EMAIL"),
        secrets.get("LINKEDIN_PASSWORD"),
    )

    personal_info = dict(config.get("personal_info") or {})
    if not personal_info.get("email"):
        personal_info["email"] = secrets.get("LINKEDIN_EMAIL", "")

    external_settings = dict(config.get("external_apply") or {})
    external_settings.update(
        {
            "enabled": True,
            "submit_mode": "automatic" if args.submit else "review",
            "allow_model_answers": True,
            "allow_vision_agent": True,
        }
    )

    results = await scraper.auto_apply_to_jobs(
        [_job_stub(url) for url in args.urls],
        max_per_run=len(args.urls),
        easy_apply_only=False,
        analyzer=analyzer,
        apply_answers=config.get("apply_answers") or {},
        skill_years=config.get("skill_years") or {},
        personal_info=personal_info,
        cv_path=cv_path,
        external_apply=external_settings,
        final_submit_enabled=bool(args.submit),
    )
    results["e2e"] = {
        "model": model_name,
        "vision_model": vision_model,
        "submit_enabled": bool(args.submit),
        "urls_tested": list(args.urls),
    }
    return results


def main():
    parser = argparse.ArgumentParser(
        description="Test the local bot on external LinkedIn applications."
    )
    parser.add_argument("urls", nargs="+")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--secrets", default="secrets.json")
    parser.add_argument("--cv")
    parser.add_argument("--model", default="gpt-oss:20b")
    parser.add_argument("--vision-model", default="qwen3-vl:8b")
    parser.add_argument(
        "--submit",
        action="store_true",
        help="Permit the bot to click the final submit button.",
    )
    args = parser.parse_args()
    result = asyncio.run(run_e2e(args))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
