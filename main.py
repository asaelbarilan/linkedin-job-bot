import asyncio
import html
import json
import sys
import logging
import yaml
import schedule
import time
from datetime import datetime
from scraper import LinkedInScraper
from scraper_indeed import IndeedScraper
from database import JobDatabase
from telegram_bot import TelegramNotifier
from analyzer import JobAnalyzer
from cv_generator import TailoredCVError, TailoredCVGenerator

# Log to both console and file
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    handlers=[
        logging.FileHandler("bot.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger()

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_INCLUDE_TITLE_KEYWORDS = [
    "data scientist",
    "machine learning engineer",
    "ml engineer",
    "ai engineer",
    "applied scientist",
    "data analyst",
    "analytics engineer",
]

DEFAULT_EXCLUDE_TITLE_KEYWORDS = [
    "software engineer",
    "backend",
    "frontend",
    "full stack",
    "devops",
    "qa",
    "security researcher",
    "malware",
    "embedded",
    "intern",
    "internship",
    "researcher",
    "research scientist",
]

DEFAULT_BLOCKED_LOCATION_KEYWORDS = [
    "india",
    "colombia",
    "pakistan",
    "bangladesh",
    "philippines",
    "argentina",
    "brazil",
    "mexico",
    "united states",
    "usa",
    "canada",
    "united kingdom",
    "uk",
    "germany",
    "france",
    "spain",
    "portugal",
    "poland",
    "romania",
    "sweden",
    "netherlands",
]


def load_config():
    with open("config.yaml", "r") as f:
        return yaml.safe_load(f)


def load_secrets():
    try:
        with open("secrets.json", "r") as f:
            return json.load(f)
    except FileNotFoundError:
        print("secrets.json not found! Please create it based on secrets.example.json")
        return None

def normalize_terms(raw_terms, fallback_terms):
    terms = raw_terms if isinstance(raw_terms, list) and raw_terms else fallback_terms
    return [str(term).strip().lower() for term in terms if str(term).strip()]

def is_title_relevant(title, include_terms, exclude_terms):
    normalized_title = (title or "").lower()
    if not normalized_title:
        return False
    if include_terms and not any(term in normalized_title for term in include_terms):
        return False
    if exclude_terms and any(term in normalized_title for term in exclude_terms):
        return False
    return True

def is_location_relevant(job_location, allowed_terms, blocked_terms, strict=True):
    normalized_location = (job_location or "").lower()

    if strict and not normalized_location:
        return False

    if blocked_terms and any(term in normalized_location for term in blocked_terms):
        return False

    # Remote jobs (worldwide/EMEA/etc.) are always allowed — no need to match a specific city.
    if any(kw in normalized_location for kw in ("remote", "worldwide", "emea", "global")):
        return True

    if allowed_terms and not any(term in normalized_location for term in allowed_terms):
        return False

    return True


async def run_bot():
    config = load_config()
    secrets = load_secrets()
    if not secrets:
        return

    db = JobDatabase()
    scraper = LinkedInScraper(secrets.get("LINKEDIN_EMAIL"), secrets.get("LINKEDIN_PASSWORD"))
    notifier = TelegramNotifier(secrets["TELEGRAM_BOT_TOKEN"], secrets["TELEGRAM_CHAT_ID"])

    analyzer = None
    llm_cfg = config.get("llm_settings", {})
    if llm_cfg.get("enabled"):
        analyzer = JobAnalyzer(
            model_name=llm_cfg["model_name"],
            cv_path=config["cv_path"],
        )

    # Form-fill LLM — fast small model for simple questions, large model for open-ended ones
    form_analyzer = None
    form_model = llm_cfg.get("form_fill_model")
    vision_model = llm_cfg.get("vision_model")
    large_model_name = llm_cfg.get("model_name")  # gpt-oss:20b — used for open-ended questions
    if form_model:
        form_analyzer = JobAnalyzer(
            model_name=form_model,
            cv_path=config["cv_path"],
            vision_model=vision_model,
            large_model=large_model_name,  # routes open-ended questions to the bigger model
        )

    # Job-specific CV generation is independent of fit-analysis enablement. It
    # uses the detailed career document as its source of truth and the current
    # CV only for compact chronology/education wording.
    cv_tailoring_cfg = config.get("cv_tailoring", {})
    cv_generator = None
    # `tailor: false` keeps the CV feature on but skips the paid per-job OpenAI
    # tailoring — the base CV is attached instead (no API cost). See config.yaml.
    tailor_cv = cv_tailoring_cfg.get("tailor", True)
    base_cv_for_attach = None
    if cv_tailoring_cfg.get("enabled", False) and not tailor_cv:
        base_cv_for_attach = (
            cv_tailoring_cfg.get("base_cv_path") or config.get("cv_path")
        )
        log.info(
            "[CV] tailor=false — attaching base CV (%s), no OpenAI calls.",
            base_cv_for_attach,
        )
    if cv_tailoring_cfg.get("enabled", False) and tailor_cv:
        try:
            cv_personal_info = dict(config.get("personal_info") or {})
            if not cv_personal_info.get("email"):
                cv_personal_info["email"] = secrets.get("LINKEDIN_EMAIL", "")
            cv_generator = TailoredCVGenerator(
                career_document_path=cv_tailoring_cfg["career_document_path"],
                base_cv_path=cv_tailoring_cfg.get("base_cv_path") or config.get("cv_path"),
                output_dir=cv_tailoring_cfg.get("output_dir", "output/cvs"),
                model_name=cv_tailoring_cfg.get("model_name", "gpt-5.6-sol"),
                api_key_path=cv_tailoring_cfg.get("api_key_path"),
                reasoning_effort=cv_tailoring_cfg.get("reasoning_effort", "high"),
                personal_info=cv_personal_info,
                max_pages=cv_tailoring_cfg.get("max_pages", 1),
                canonical_workstreams=cv_tailoring_cfg.get(
                    "canonical_workstreams"
                ),
                canonical_projects=cv_tailoring_cfg.get("canonical_projects"),
                preserved_workstream_bodies=cv_tailoring_cfg.get(
                    "preserved_workstream_bodies"
                ),
                preserved_projects=cv_tailoring_cfg.get("preserved_projects"),
                required_publication_title=cv_tailoring_cfg.get(
                    "required_publication_title"
                ),
                max_edit_cycles=cv_tailoring_cfg.get("max_edit_cycles", 10),
                job_cache_dir=cv_tailoring_cfg.get(
                    "job_cache_dir", "output/job_cache"
                ),
                baseline_cv_json_path=cv_tailoring_cfg.get(
                    "baseline_cv_json_path", "cv_baseline.json"
                ),
                fixed_typography=cv_tailoring_cfg.get(
                    "fixed_typography", False
                ),
            )
            log.info(
                "[CV] OpenAI tailoring enabled. model=%s reasoning=%s source=%s",
                cv_generator.model_name,
                cv_generator.reasoning_effort,
                cv_generator.career_document_path,
            )
        except (KeyError, TailoredCVError) as exc:
            log.error("[CV] Tailoring disabled for this run: %s", exc)

    print(f"[{datetime.now()}] Starting job search...")

    search_criteria = config["search_criteria"]
    free_search_mode = bool(search_criteria.get("free_search_mode", False))
    if free_search_mode:
        print("Search mode: FREE TEXT")
    else:
        print("Search mode: STRUCTURED FILTERS")

    # A job description is required for both fit analysis and meaningful CV tailoring.
    need_descriptions = analyzer is not None or cv_generator is not None

    # --- LinkedIn ---
    use_recommendations = bool(search_criteria.get("use_recommendations", False))
    if use_recommendations:
        log.info("LinkedIn mode: RECOMMENDATIONS (personalised feed)")
    jobs = await scraper.search_jobs(
        search_criteria["keywords"],
        search_criteria["location"],
        max_jobs=search_criteria.get("max_jobs", 200),
        posted_at=search_criteria.get("posted_at", "past_24h"),
        remote=search_criteria.get("remote"),
        job_type=search_criteria.get("job_type"),
        strict_location=search_criteria.get("strict_location", True),
        easy_apply=search_criteria.get("easy_apply", False),
        free_search=free_search_mode,
        fetch_descriptions=need_descriptions,
        use_recommendations=use_recommendations,
    )
    log.info(f"LinkedIn: {len(jobs)} jobs collected.")

    # --- Indeed (if enabled) ---
    if config.get("indeed", {}).get("enabled", False):
        indeed_scraper = IndeedScraper()
        indeed_jobs = await indeed_scraper.search_jobs(
            keywords=search_criteria["keywords"],
            location=config["indeed"].get("location", search_criteria["location"]),
            max_jobs=config["indeed"].get("max_jobs", 50),
            posted_at=search_criteria.get("posted_at", "past_24h"),
        )
        log.info(f"Indeed: {len(indeed_jobs)} jobs collected.")
        jobs.extend(indeed_jobs)

    log.info(f"Total jobs collected from all sources: {len(jobs)}")

    role_filters = config.get("role_filters", {})
    include_terms = normalize_terms(role_filters.get("include_title_keywords"), DEFAULT_INCLUDE_TITLE_KEYWORDS)
    exclude_terms = normalize_terms(role_filters.get("exclude_title_keywords"), DEFAULT_EXCLUDE_TITLE_KEYWORDS)
    log.info(f"Role filter active. include={len(include_terms)} exclude={len(exclude_terms)}")

    location_filters = config.get("location_filters", {})
    default_allowed = [search_criteria.get("location", "")]
    allowed_location_terms = normalize_terms(location_filters.get("allowed_keywords"), default_allowed)
    blocked_location_terms = normalize_terms(location_filters.get("blocked_keywords"), DEFAULT_BLOCKED_LOCATION_KEYWORDS)
    strict_location_check = bool(search_criteria.get("strict_location", True))
    log.info(
        f"Location filter active. allowed={allowed_location_terms} "
        f"blocked={len(blocked_location_terms)} strict={strict_location_check}"
    )

    new_jobs_found = 0
    jobs_to_auto_apply = []
    auto_apply_settings = config.get("auto_apply", {})
    auto_apply_enabled = bool(auto_apply_settings.get("enabled", False))

    for job in jobs:
        title = job.get("title", "Unknown")
        if not is_title_relevant(title, include_terms, exclude_terms):
            log.info(f"[SKIP-TITLE]    {title}")
            continue
        if not is_location_relevant(
            job.get("location"),
            allowed_location_terms,
            blocked_location_terms,
            strict=strict_location_check,
        ):
            log.info(f"[SKIP-LOCATION] {title} | {job.get('location', 'N/A')}")
            continue

        is_new = db.is_job_new(job["id"])
        if not is_new:
            log.info(f"[SKIP-DB]       {title} (already seen)")
            continue

        log.info(f"[NEW JOB] {title} at {job['company']} | {job.get('location')}")

        is_good_fit = True
        reasoning = "LLM analysis disabled."

        # When OpenAI CV tailoring is enabled, its source-rich GPT-5.6 analysis
        # becomes the authoritative fit assessment. Keep the older Ollama
        # analyzer only as a fallback for installations without CV tailoring.
        if analyzer and not cv_generator:
            if job.get("description") and len(job["description"]) > 100:
                log.info(f"  > AI analysis for: {title}")
                is_good_fit, reasoning, missing_hard, fixable, is_fixable, tweak_guide = await analyzer.analyze_fit(title, job["description"])
                log.info(f"  > AI result: {'PASS' if is_good_fit else ('FIXABLE' if is_fixable else 'FAIL')}")
                job["analysis"] = {
                    "reasoning": reasoning,
                    "missing_hard": missing_hard,
                    "fixable": fixable,
                    "is_fixable": is_fixable,
                    "tweak_guide": tweak_guide,
                    "status": "Perfect Match" if is_good_fit else "Fixable Match"
                }
                should_notify = is_good_fit or is_fixable
            else:
                log.info("  > No description found, skipping AI.")
                should_notify = False
                reasoning = "No description."
        else:
            should_notify = True

        if should_notify:
            cv_fit_eligible = cv_generator is None
            if cv_generator:
                try:
                    cv_result = await asyncio.to_thread(
                        cv_generator.generate_for_job, job
                    )
                    job["tailored_cv_path"] = str(cv_result.pdf_path)
                    job["tailored_cv_audit_path"] = str(cv_result.audit_path)
                    log.info(
                        "  > Tailored CV created (%s pages): %s",
                        cv_result.page_count,
                        cv_result.pdf_path,
                    )
                    fit = cv_result.fit_analysis
                    minimum_score = int(
                        cv_tailoring_cfg.get("minimum_fit_score", 6)
                    )
                    block_hard_gaps = bool(
                        cv_tailoring_cfg.get("block_hard_gaps", True)
                    )
                    cv_fit_eligible = (
                        fit["fit_score"] >= minimum_score
                        and (not block_hard_gaps or not fit["hard_gaps"])
                    )
                    verdict_labels = {
                        "strong_match": "Strong Match",
                        "good_match": "Good Match",
                        "stretch": "Stretch Match",
                        "poor_match": "Poor Match",
                    }
                    job["analysis"] = {
                        "fit_score": fit["fit_score"],
                        "verdict": fit["verdict"],
                        "status": verdict_labels.get(
                            fit["verdict"], "Fit Analyzed"
                        ),
                        "reasoning": fit["rationale"],
                        "strengths": fit["matching_strengths"],
                        "missing_hard": ", ".join(fit["hard_gaps"]),
                        "fixable": ", ".join(fit["fixable_gaps"]),
                        "is_fixable": not fit["hard_gaps"],
                        "tweak_guide": (
                            "The attached CV emphasizes the strongest matching "
                            "evidence and source-supported keywords."
                        ),
                    }
                    job["cv_fit_eligible"] = cv_fit_eligible
                    log.info(
                        "  > OpenAI fit: %s/10 (%s), auto-apply=%s",
                        fit["fit_score"],
                        fit["verdict"],
                        cv_fit_eligible,
                    )
                except TailoredCVError as exc:
                    # Continue with the configured base CV. A bad model response
                    # must never block notification or upload unverified claims.
                    log.error("  > Tailored CV failed; using base CV: %s", exc)
                    job["cv_fit_eligible"] = False

            # Cost-saving mode (tailor=false): attach the base CV, no OpenAI.
            if base_cv_for_attach and not job.get("tailored_cv_path"):
                job["tailored_cv_path"] = str(base_cv_for_attach)

            log.info(f"  > Notifying Telegram + queuing for apply: {title}")
            contacts = await scraper.get_company_contacts(job["company"])
            analysis_data = job.get("analysis")
            await notifier.send_job_notification(job, contacts, analysis_data)
            if (
                job.get("tailored_cv_path")
                and cv_tailoring_cfg.get("send_to_telegram", True)
            ):
                await notifier.send_document(
                    job["tailored_cv_path"],
                    caption=(
                        f"Tailored CV: {job.get('title', 'Unknown')} "
                        f"@ {job.get('company', 'Unknown')}"
                    ),
                )

            if auto_apply_enabled and cv_fit_eligible:
                jobs_to_auto_apply.append(job)
            elif auto_apply_enabled and cv_generator:
                log.info(
                    "  > Auto-apply blocked by OpenAI fit policy: %s", title
                )

            db.add_job(job["id"], title, job["company"], job["link"])
            new_jobs_found += 1
        else:
            if "LLM failed" not in reasoning:
                log.info(f"  > Not a good fit, skipping: {title}")
                db.add_job(job["id"], title, job["company"], job["link"])
            else:
                log.info(f"  > AI error, will retry: {title}")

        await asyncio.sleep(1)

    log.info(f"--- Filter summary: {new_jobs_found} new jobs queued for apply out of {len(jobs)} scraped ---")

    if auto_apply_enabled and jobs_to_auto_apply:
        max_per_run = int(auto_apply_settings.get("max_per_run", 2))
        easy_apply_only = bool(auto_apply_settings.get("easy_apply_only", True))
        external_apply_settings = config.get("external_apply") or {}
        log.info(f"[AUTO-APPLY] Starting for {len(jobs_to_auto_apply)} jobs (max_per_run={max_per_run or 'all'})")
        if easy_apply_only and external_apply_settings.get("enabled", False):
            log.warning(
                "[AUTO-APPLY] external_apply is enabled, but easy_apply_only "
                "prevents external applications."
            )
        personal_info = config.get("personal_info", {})
        # Use LINKEDIN_EMAIL as email fallback for external forms
        if not personal_info.get("email"):
            personal_info["email"] = secrets.get("LINKEDIN_EMAIL", "")

        apply_results = await scraper.auto_apply_to_jobs(
            jobs_to_auto_apply,
            max_per_run=max_per_run,
            easy_apply_only=easy_apply_only,
            analyzer=form_analyzer,
            apply_answers=config.get("apply_answers") or {},
            skill_years=config.get("skill_years") or {},
            personal_info=personal_info,
            cv_path=config.get("cv_path"),
            external_apply=external_apply_settings,
        )
        for job_id in apply_results.get("applied_job_ids", []):
            db.mark_applied(job_id)
        log.info(f"[AUTO-APPLY] Result: {apply_results}")

        # Send Telegram summary of actually submitted applications.
        applied_ids = set(apply_results.get("applied_job_ids", []))
        job_lookup = {job.get("id"): job for job in jobs_to_auto_apply}

        lines = ["✅ <b>Auto-Apply Submitted</b>" if applied_ids else "ℹ️ <b>Auto-Apply Summary</b>"]
        if applied_ids:
            for job_id in applied_ids:
                job = job_lookup.get(job_id)
                if job:
                    lines.append(f"- {job.get('title', 'Unknown')} @ {job.get('company', 'Unknown')}")
        else:
            lines.append("No jobs were auto-submitted this run.")
        lines.append("")
        lines.append(
            f"Attempted: {apply_results.get('attempted', 0)} | "
            f"Applied: {apply_results.get('applied', 0)} | "
            f"Skipped: {apply_results.get('skipped', 0)}"
        )
        await notifier.send_message("\n".join(lines))

        # Notify about jobs that need manual apply (non-Easy-Apply / external sources)
        manual_jobs = apply_results.get("manual_apply", [])
        if manual_jobs:
            manual_lines = ["📋 <b>Manual Apply Required</b>"]
            for job in manual_jobs:
                src = job.get("source", "?").capitalize()
                external = job.get("external_apply") or {}
                apply_link = external.get("apply_url") or job.get("link", "")
                provider = external.get("provider")
                reason = external.get("reason")
                missing = external.get("missing_fields") or []
                manual_lines.append(
                    f"- [{html.escape(str(provider or src))}] "
                    f"{html.escape(str(job.get('title','?')))} @ "
                    f"{html.escape(str(job.get('company','?')))}\n"
                    f"  <a href='{html.escape(str(apply_link), quote=True)}'>"
                    "Open application</a>"
                )
                if reason:
                    manual_lines.append(
                        f"  Reason: {html.escape(str(reason))}"
                    )
                if missing:
                    manual_lines.append(
                        "  Missing: "
                        + html.escape(", ".join(str(item) for item in missing))
                    )
            await notifier.send_message("\n".join(manual_lines))

        review_jobs = apply_results.get("review_ready", [])
        if review_jobs:
            review_lines = [
                "👀 <b>External Applications Ready for Review</b>",
                "The forms were filled but not submitted.",
            ]
            for job in review_jobs:
                external = job.get("external_apply") or {}
                apply_link = external.get("apply_url") or job.get("link", "")
                review_lines.append(
                    f"- [{html.escape(str(external.get('provider', 'external')))}] "
                    f"{html.escape(str(job.get('title','?')))} @ "
                    f"{html.escape(str(job.get('company','?')))}\n"
                    f"  <a href='{html.escape(str(apply_link), quote=True)}'>"
                    "Open application</a>"
                )
            await notifier.send_message("\n".join(review_lines))

    print(f"[{datetime.now()}] Search complete. Found {new_jobs_found} new jobs.")


def job_wrapper():
    asyncio.run(run_bot())


if __name__ == "__main__":
    config = load_config()
    check_time = config.get("check_time", "10:00")

    print(f"Bot scheduled to run daily at {check_time}")
    schedule.every().day.at(check_time).do(job_wrapper)

    # Run once at start for testing (optional)
    job_wrapper()

    while True:
        schedule.run_pending()
        time.sleep(60)
