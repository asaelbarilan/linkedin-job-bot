import sys
import argparse
import asyncio
import json
import yaml
from pathlib import Path

from playwright.async_api import async_playwright
from analyzer import JobAnalyzer

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


DEFAULT_JOB_URL = "https://www.linkedin.com/jobs/view/4403039827"
PROFILE_SELECTOR = ".global-nav__me, .global-nav__primary-link-me-menu-trigger"
LOGGED_IN_FALLBACK_SELECTORS = (
    "input[placeholder='Search']",
    "a[href*='/feed/']",
    "a[href*='/jobs/']",
    ".global-nav",
)


def load_secrets():
    secrets_path = Path("secrets.json")
    if not secrets_path.exists():
        raise FileNotFoundError("secrets.json not found. Create it from secrets.example.json first.")
    with secrets_path.open("r", encoding="utf-8") as f:
        return json.load(f)


async def fill_easy_apply_form(page, analyzer=None, apply_answers=None, skill_years=None):
    """Fill visible Easy Apply form fields. Checks config first, then LLM for unknown questions."""
    _answers = apply_answers or {}
    _years = skill_years or {}

    async def get_answer(question: str) -> str | None:
        # 1. Config lookup (fast, accurate)
        found = lookup_answer(question, _answers, _years)
        if found:
            return found
        # 2. LLM for dynamic/unknown questions
        if analyzer:
            return await analyzer.answer_form_question(question)
        return None

    try:
        # --- Radio / Yes-No fieldsets ---
        for fieldset in await page.query_selector_all("fieldset"):
            legend = await fieldset.query_selector("legend")
            if not legend:
                continue
            question = (await legend.inner_text()).strip()
            answer = await get_answer(question)
            if not answer:
                q_lower = question.lower()
                auth_kws = ["authorized", "eligible", "citizen", "right to work", "legally", "permit"]
                if any(kw in q_lower for kw in auth_kws):
                    answer = "yes"
                elif any(kw in q_lower for kw in ["doctor of philosophy", "phd", "doctorate"]):
                    answer = "no"
                elif any(kw in q_lower for kw in ["master", "bachelor", "undergraduate"]) and "level of education" in q_lower:
                    answer = "yes"
                elif any(kw in q_lower for kw in ["sponsorship", "visa sponsor"]):
                    answer = "no"
            if answer:
                for radio in await fieldset.query_selector_all("input[type='radio']"):
                    label = await radio.evaluate(
                        "el => (el.labels && el.labels[0] ? el.labels[0].innerText : '').toLowerCase()"
                    )
                    if answer.lower() in label:
                        if not await radio.is_checked():
                            await radio.click()
                        break

        # --- Text / Number inputs ---
        for inp in await page.query_selector_all(
            "input[type='text'], input[type='number'], input[type='tel'], input[type='email']"
        ):
            try:
                if not await inp.is_visible():
                    continue
                if (await inp.input_value()).strip():
                    continue
                question = (await inp.get_attribute("aria-label") or await inp.get_attribute("placeholder") or "").strip()
                if not question:
                    continue
                answer = await get_answer(question)
                if answer:
                    await inp.fill(answer)
                    print(f"[TestApply] Filled '{question[:60]}' -> '{answer}'")
            except Exception:
                pass

        # --- Native <select> ---
        for sel in await page.query_selector_all("select"):
            try:
                if not await sel.is_visible():
                    continue
                question = (await sel.get_attribute("aria-label") or "").strip()
                if not question:
                    continue
                answer = await get_answer(question)
                if answer:
                    try:
                        await sel.select_option(label=answer)
                    except Exception:
                        try:
                            await sel.select_option(value=answer)
                        except Exception:
                            pass
            except Exception:
                pass
    except Exception as e:
        print(f"[TestApply] Form fill warning: {e}")


def load_llm_config():
    config_path = Path("config.yaml")
    if not config_path.exists():
        return "qwen3.5:2b", "cv.pdf", {}, {}
    with config_path.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    llm = cfg.get("llm_settings", {})
    model = llm.get("form_fill_model") or llm.get("model_name", "qwen3.5:2b")
    cv_path = cfg.get("cv_path", "cv.pdf")
    apply_answers = cfg.get("apply_answers") or {}
    skill_years = cfg.get("skill_years") or {}
    return model, cv_path, apply_answers, skill_years


def lookup_answer(question: str, apply_answers: dict, skill_years: dict) -> str | None:
    """Check config for a known answer before calling the LLM."""
    q = question.lower()
    # 1. skill_years: match on "year" + skill name
    if "year" in q:
        for skill, years in skill_years.items():
            if skill.lower() in q:
                return str(years)
    # 2. apply_answers: general keyword match
    for key, val in apply_answers.items():
        if key.lower() in q:
            return str(val) if val != "" else None
    return None


async def login(page, email, password):
    print("[TestApply] Opening LinkedIn login...")
    await page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded")

    username_input = None
    password_input = None
    try:
        await page.wait_for_selector("#username", timeout=10000)
        username_input = await page.query_selector("#username")
        password_input = await page.query_selector("#password")
    except Exception:
        pass

    if username_input and password_input:
        print("[TestApply] Login form found, filling credentials...")
        await page.fill("#username", email)
        await page.fill("#password", password)
        await page.click('button[type="submit"]')
    else:
        print("[TestApply] Login form not found immediately, checking if already logged in...")

    async def is_logged_in_state():
        current_url = (page.url or "").lower()
        if "linkedin.com" in current_url and "/login" not in current_url and "/checkpoint" not in current_url:
            return True
        for selector in (PROFILE_SELECTOR, *LOGGED_IN_FALLBACK_SELECTORS):
            try:
                el = await page.query_selector(selector)
                if el:
                    return True
            except Exception:
                pass
        return False

    for _ in range(10):
        if await is_logged_in_state():
            print(f"[TestApply] Login confirmed. Current URL: {page.url}")
            return True
        await asyncio.sleep(2)

    print("[TestApply] Could not confirm login yet.")
    print("[TestApply] If you see verification/login in browser, complete it manually now...")
    for _ in range(120):
        if await is_logged_in_state():
            print(f"[TestApply] Login confirmed after manual step. Current URL: {page.url}")
            return True
        await asyncio.sleep(2)

    print(f"[TestApply] Login still not confirmed. Current URL: {page.url}")
    return False


async def dismiss_modal(page):
    try:
        dismiss_btn = await page.query_selector("button[aria-label='Dismiss']")
        if dismiss_btn:
            await dismiss_btn.click()
            await asyncio.sleep(1)
            discard_btn = await page.query_selector(
                "button[data-control-name='discard_application_confirm_btn']"
            )
            if discard_btn:
                await discard_btn.click()
                await asyncio.sleep(1)
    except Exception:
        pass


async def _first_visible_handle(page, selectors):
    for selector in selectors:
        try:
            candidates = await page.query_selector_all(selector)
            for candidate in candidates:
                if await candidate.is_visible():
                    return candidate
        except Exception:
            pass
    return None


async def find_apply_button(page):
    # Prefer Easy Apply, fallback to generic Apply
    selectors = [
        "button.jobs-apply-button",
        "button:has-text('Easy Apply')",
        "button:has-text('Apply')",
        "a:has-text('Easy Apply')",
    ]

    # Try multiple attempts with scrolling because LinkedIn content can lazy-render.
    for _ in range(8):
        btn = await _first_visible_handle(page, selectors)
        if btn:
            return btn
        await page.mouse.wheel(0, 800)
        await asyncio.sleep(1)
    return None


async def find_step_button(page, labels):
    # Find action buttons inside Easy Apply modal or page by text labels.
    selectors = [f"button:has-text('{label}')" for label in labels]
    selectors += [f"button[aria-label*='{label}']" for label in labels]

    # Search repeatedly while scrolling modal/page so hidden buttons become visible.
    for _ in range(10):
        btn = await _first_visible_handle(page, selectors)
        if btn:
            return btn
        # Scroll the modal if present, otherwise page
        try:
            modal = await page.query_selector(".jobs-easy-apply-content, [role='dialog']")
            if modal:
                await modal.evaluate("el => el.scrollTop += 600")
            else:
                await page.mouse.wheel(0, 600)
        except Exception:
            pass
        await asyncio.sleep(1)
    return None


async def test_apply(job_url, submit):
    secrets = load_secrets()
    email = secrets.get("LINKEDIN_EMAIL")
    password = secrets.get("LINKEDIN_PASSWORD")

    if not email or not password:
        raise ValueError("LINKEDIN_EMAIL / LINKEDIN_PASSWORD are missing in secrets.json")

    model_name, cv_path, apply_answers, skill_years = load_llm_config()
    analyzer = None
    if model_name and cv_path:
        try:
            analyzer = JobAnalyzer(model_name=model_name, cv_path=cv_path)
            print(f"[TestApply] LLM analyzer ready (model={model_name}, cv={cv_path})")
        except Exception as e:
            print(f"[TestApply] Could not load analyzer: {e} -- will skip LLM form filling")
    print(f"[TestApply] Config: {len(skill_years)} skill_years entries, {len(apply_answers)} apply_answers entries")

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=False,
            args=["--start-maximized"],
        )
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 800},
            locale="en-US",
        )
        page = await context.new_page()

        logged_in = await login(page, email, password)
        if not logged_in:
            await browser.close()
            return 1

        print(f"[TestApply] Opening job: {job_url}")
        await page.goto(job_url, wait_until="domcontentloaded")
        await asyncio.sleep(2)

        apply_btn = await find_apply_button(page)
        if not apply_btn:
            print("[TestApply] No apply button found after retries/scrolling.")
            await browser.close()
            return 2

        btn_text = ((await apply_btn.inner_text()) or "").strip()
        print(f"[TestApply] Apply button text: '{btn_text}'")

        await apply_btn.click()
        await asyncio.sleep(2)

        for step in range(1, 12):
            try:
                # Fill form fields — config first, LLM fallback
                await fill_easy_apply_form(page, analyzer, apply_answers, skill_years)
                await asyncio.sleep(1)

                # Check for validation errors before proceeding
                validation_errors = await page.query_selector_all(
                    ".artdeco-inline-feedback__message, [aria-live='assertive'], .fb-form-element__error-text"
                )
                has_errors = False
                for err in validation_errors:
                    try:
                        err_text = (await err.inner_text()).strip()
                        if err_text and "invalid" in err_text.lower():
                            print(f"[TestApply] Validation error: {err_text} -- retrying fill...")
                            has_errors = True
                    except Exception:
                        pass
                if has_errors:
                    await asyncio.sleep(2)
                    await fill_easy_apply_form(page, analyzer, apply_answers, skill_years)
                    await asyncio.sleep(1)

                submit_btn = await find_step_button(page, ["Submit application", "Submit"])
                review_btn = await find_step_button(page, ["Review your application", "Review"])
                next_btn   = await find_step_button(page, ["Continue to next step", "Next"])

                if submit_btn:
                    if submit:
                        await submit_btn.click()
                        await asyncio.sleep(2)
                        print(f"[TestApply] Submitted successfully at step {step}.")
                    else:
                        print(f"[TestApply] Reached final submit at step {step}.")
                        print("[TestApply] DRY RUN -- not submitting. Run with --submit to actually apply.")
                    break

                if review_btn:
                    print(f"[TestApply] Clicking Review (step {step})...")
                    await review_btn.click()
                    await asyncio.sleep(2)
                    continue

                if next_btn:
                    print(f"[TestApply] Clicking Next (step {step})...")
                    await next_btn.click()
                    await asyncio.sleep(2)
                    continue

                print("[TestApply] No Next/Review/Submit found — stopping.")
                break

            except Exception as e:
                if "TargetClosedError" in type(e).__name__ or "Target page" in str(e):
                    print(f"[TestApply] Browser page closed unexpectedly at step {step}. LinkedIn may have redirected.")
                else:
                    print(f"[TestApply] Error at step {step}: {e}")
                break

        if not submit:
            try:
                await dismiss_modal(page)
            except Exception:
                pass

        await browser.close()
        return 0


def parse_args():
    parser = argparse.ArgumentParser(description="Test LinkedIn apply capability for one job URL.")
    parser.add_argument("--url", default=DEFAULT_JOB_URL, help="LinkedIn job URL to test.")
    parser.add_argument(
        "--submit",
        action="store_true",
        help="Actually submit if direct submit button is available.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    exit_code = asyncio.run(test_apply(args.url, args.submit))
    raise SystemExit(exit_code)
