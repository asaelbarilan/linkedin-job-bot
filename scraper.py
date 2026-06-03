import asyncio
import os
from playwright.async_api import async_playwright
import urllib.parse

# Persistent browser profile directory — saves cookies between runs so login is only needed once.
BROWSER_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser_data")

class LinkedInScraper:
    def __init__(self, email, password):
        self.email = email
        self.password = password

    async def _launch_context(self, p):
        """Launch a persistent browser context that saves cookies between runs."""
        os.makedirs(BROWSER_DATA_DIR, exist_ok=True)
        context = await p.chromium.launch_persistent_context(
            BROWSER_DATA_DIR,
            headless=False,
            args=["--start-maximized"],
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 800},
            locale="en-US",
        )
        return context

    async def login(self, page):
        print("Logging into LinkedIn...")

        async def is_logged_in_state():
            current_url = (page.url or "").lower()
            if (
                "linkedin.com" in current_url
                and "/login" not in current_url
                and "/checkpoint" not in current_url
                and "/authwall" not in current_url
            ):
                # Also confirm a nav element exists (not just a redirect page)
                for selector in (".global-nav", "a[href*='/feed/']", "a[href*='/jobs/']"):
                    try:
                        el = await page.query_selector(selector)
                        if el:
                            return True
                    except Exception:
                        pass
            return False

        # Step 1: Try the feed directly — works if cookies are still valid.
        try:
            await page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(2)
        except Exception:
            pass

        if await is_logged_in_state():
            print("Login successful (session cookie still valid).")
            return True

        # Step 2: Go to login page and fill credentials.
        try:
            await page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(2)
        except Exception:
            pass

        if await is_logged_in_state():
            print("Login successful (redirected from login page — already logged in).")
            return True

        username_input = None
        password_input = None
        try:
            await page.wait_for_selector("#username", timeout=15000)
            username_input = await page.query_selector("#username")
            password_input = await page.query_selector("#password")
        except Exception:
            pass

        if username_input and password_input:
            print("Filling login credentials...")
            await page.fill("#username", self.email)
            await page.fill("#password", self.password)
            await page.click('button[type="submit"]')
        else:
            print("Login form not found — may need manual verification in the browser window.")

        # Step 3: Wait up to 3 minutes for login (covers manual 2FA/CAPTCHA).
        for _ in range(90):
            if await is_logged_in_state():
                print("Login successful!")
                return True
            await asyncio.sleep(2)

        print("Login timed out. Check browser window and try again.")
        return False

    def _get_posted_at_filter(self, posted_at):
        mapping = {
            "past_24h": "r86400",
            "past_week": "r604800",
            "past_month": "r2592000",
        }
        return mapping.get(posted_at, "r86400")

    def _get_geo_id(self, location):
        mapping = {
            # Specific districts (preferred — gives more relevant results)
            "tel aviv": "104243116",
            "tel aviv district": "104243116",
            "haifa": "101981927",
            "jerusalem": "101931024",
            "center district": "104564839",
            # Countries (broad — use only if district not available)
            "israel": "101620260",
            "united states": "103644278",
            "usa": "103644278",
            "united kingdom": "101165590",
            "uk": "101165590",
            "germany": "101282230",
            "france": "105015875",
            "canada": "101174742",
        }
        return mapping.get((location or "").strip().lower())

    def _get_job_type_filter(self, job_type):
        mapping = {
            "full-time": "F",
            "part-time": "P",
            "contract": "C",
            "temporary": "T",
            "internship": "I",
            "volunteer": "V",
            "other": "O",
        }
        return mapping.get((job_type or "").strip().lower())

    async def search_jobs(
        self,
        keywords,
        location,
        max_jobs=100,
        posted_at="past_24h",
        remote=None,
        job_type=None,
        strict_location=True,
        easy_apply=False,
        free_search=False,
        fetch_descriptions=True,
        use_recommendations=False,
    ):
        async with async_playwright() as p:
            context = await self._launch_context(p)
            page = await context.new_page()

            # Login if needed (optional for public search, but better for details)
            if self.email and self.password:
                logged_in = await self.login(page)
                if not logged_in:
                    print("[Scraper] Login not confirmed. Will still try search URL once.")

            if use_recommendations:
                base_url = ""  # not used in recommendations mode
                print("  [Scraper] Mode: RECOMMENDATIONS (personalised jobs feed)")
            else:
                # Construct search URL matching what LinkedIn generates on manual search.
                location_display = (location or "").strip().title()  # "israel" → "Israel"
                params = {
                    "keywords": keywords,
                    "location": location_display,
                    "origin": "JOB_SEARCH_PAGE_SEARCH_BUTTON",
                }

                if not free_search:
                    time_filter = self._get_posted_at_filter(posted_at)
                    params["f_TPR"] = time_filter

                    geo_id = self._get_geo_id(location)
                    if geo_id:
                        params["geoId"] = geo_id

                    if remote is True:
                        params["f_WT"] = "2"
                    if easy_apply:
                        params["f_AL"] = "true"

                    job_type_filter = self._get_job_type_filter(job_type)
                    if job_type_filter:
                        params["f_JT"] = job_type_filter

                base_url = f"https://www.linkedin.com/jobs/search/?{urllib.parse.urlencode(params)}"

            jobs = []
            seen_job_ids = set()
            JOBS_PER_PAGE = 25  # LinkedIn always returns 25 per page

            # Covers both search results AND collections/recommendations pages
            CARD_SEL = (
                "li[data-occludable-job-id], "          # collections / recommendations
                "li.jobs-search-results__list-item, "   # search results
                "div.job-card-container, "
                ".base-card, "
                ".base-search-card, "
                "div[data-job-id]"
            )

            SCROLL_JS = """
                () => {
                    const card = document.querySelector(
                        'li[data-occludable-job-id], li.jobs-search-results__list-item, div.job-card-container, .base-card'
                    );
                    if (!card) { window.scrollTo(0, document.body.scrollHeight); return; }
                    let node = card.parentElement;
                    while (node && node !== document.body) {
                        if (node.scrollHeight > node.clientHeight + 5) {
                            node.scrollTop = node.scrollHeight;
                            return;
                        }
                        node = node.parentElement;
                    }
                    window.scrollTo(0, document.body.scrollHeight);
                }
            """

            async def _collect_cards(pg, label=""):
                """Parse all visible job cards on pg and append new ones to jobs."""
                card_elems = await pg.query_selector_all(
                    CARD_SEL
                )
                found_new = 0
                for i, card in enumerate(card_elems):
                    if len(jobs) >= max_jobs:
                        break
                    try:
                        title_elem = await card.query_selector(
                            ".job-card-list__title, "
                            ".job-card-container__link, "
                            ".base-search-card__title, "
                            "a[href*='/jobs/view/'] strong, "
                            "h3, h4"
                        )
                        company_elem = await card.query_selector(
                            ".job-card-container__primary-description, "
                            ".job-card-container__company-name, "
                            ".base-search-card__subtitle, "
                            ".artdeco-entity-lockup__subtitle"
                        )
                        location_elem = await card.query_selector(
                            ".job-card-container__metadata-item, "
                            ".job-search-card__location, "
                            ".base-search-card__metadata, "
                            ".artdeco-entity-lockup__caption, "
                            ".job-card-container__metadata-wrapper li"
                        )
                        link_elem = await card.query_selector("a[href*='/jobs/view/'], a")

                        if not title_elem:
                            title_elem = await card.query_selector("a[href*='/jobs/view/']")
                        if not title_elem:
                            continue

                        # Title may be duplicated ("Senior AI Engineer\nSenior AI Engineer") — take first line
                        title = (await title_elem.inner_text()).strip().split("\n")[0].strip()
                        if not title or title.lower() == "new":
                            title = await title_elem.get_attribute("aria-label") or title

                        company = (await company_elem.inner_text()).strip().split("\n")[0] if company_elem else "Unknown"
                        location_text = (await location_elem.inner_text()).strip() if location_elem else ""

                        # Try data-occludable-job-id first (recommendations page)
                        job_id = (await card.get_attribute("data-occludable-job-id") or "").strip()

                        link = await link_elem.get_attribute("href") if link_elem else None
                        if not link and title_elem:
                            link = await title_elem.get_attribute("href")

                        if job_id:
                            full_link = f"https://www.linkedin.com/jobs/view/{job_id}/"
                        elif link:
                            if not link.startswith("http"):
                                link = "https://www.linkedin.com" + link
                            full_link = link.split("?")[0]
                            job_id = full_link.split("/view/")[-1].strip("/")
                        else:
                            continue

                        if not job_id:
                            continue

                        if job_id in seen_job_ids:
                            continue
                        seen_job_ids.add(job_id)

                        if strict_location:
                            norm_target = (location or "").strip().lower()
                            norm_loc = location_text.lower()
                            if not norm_loc or norm_target not in norm_loc:
                                continue

                        is_easy = False
                        try:
                            # Check footer items for "Easy Apply" text (most reliable)
                            footer_items = await card.query_selector_all(
                                ".job-card-list__footer-wrapper li, "
                                ".job-card-container__footer-item, "
                                ".job-card-container__apply-method"
                            )
                            for fi in footer_items:
                                fi_text = (await fi.inner_text()).strip().lower()
                                if "easy apply" in fi_text:
                                    is_easy = True
                                    break
                        except Exception:
                            pass

                        safe_title = title.encode("ascii", "replace").decode("ascii")
                        safe_co = company.encode("ascii", "replace").decode("ascii")
                        ea_tag = " [EA]" if is_easy else ""
                        print(f"    [{label}{i}] {safe_title} @ {safe_co}{ea_tag}")

                        jobs.append({
                            "id": job_id,
                            "title": title,
                            "company": company,
                            "link": full_link,
                            "location": location_text,
                            "source": "linkedin",
                            "easy_apply": is_easy,
                        })
                        found_new += 1
                    except Exception as e:
                        print(f"    [{label}{i}] Error: {e}")
                return found_new

            async def load_page_and_collect(start_offset: int, page_index: int):
                """Navigate to a search-result page URL and collect job cards."""
                paged_url = base_url + f"&start={start_offset}"
                print(f"  [Scraper] Loading page {page_index} (start={start_offset})")
                await page.goto(paged_url, wait_until="domcontentloaded")

                current_url = (page.url or "").lower()
                if "/login" in current_url or "/checkpoint" in current_url or "/authwall" in current_url:
                    print("[Scraper] Redirected to login/checkpoint. Stopping.")
                    return False

                try:
                    await page.wait_for_selector(
                        CARD_SEL,
                        timeout=20000,
                    )
                except Exception:
                    print(f"  [Scraper] No job cards found on page {page_index}.")
                    return False

                await asyncio.sleep(1)
                for _ in range(2):
                    await page.evaluate(SCROLL_JS)
                    await asyncio.sleep(0.8)

                job_cards = await page.query_selector_all(
                    CARD_SEL
                )
                print(f"  [Scraper] Page {page_index}: {len(job_cards)} cards visible.")
                found_new = await _collect_cards(page, label=f"p{page_index}.")
                return found_new if job_cards else 0

            if use_recommendations:
                # Go directly to the full recommendations page (LinkedIn SPA — no click needed)
                # NOTE: f_TPR time filter is NOT added here — it causes 0 results on the
                # collections page. LinkedIn shows all recommendations regardless of post date.
                rec_url = (
                    "https://www.linkedin.com/jobs/collections/recommended/"
                    "?discover=recommended&discoveryOrigin=JOBS_HOME_JYMBII"
                )
                print(f"  [Scraper] Loading recommendations: {rec_url}")
                await page.goto(rec_url, wait_until="domcontentloaded")
                await asyncio.sleep(3)

                current_url = (page.url or "").lower()
                if "/login" in current_url or "/checkpoint" in current_url or "/authwall" in current_url:
                    print("[Scraper] Redirected to login. Stopping.")
                    await context.close()
                    return jobs

                # Wait for job cards
                try:
                    await page.wait_for_selector(
                        "li[data-occludable-job-id]",
                        timeout=25000,
                    )
                except Exception:
                    print("  [Scraper] No job cards found on recommendations page.")
                    # Debug: print page title so we know where we ended up
                    try:
                        print(f"  [Scraper] Page title: {await page.title()}")
                    except Exception:
                        pass
                    await context.close()
                    return jobs

                await asyncio.sleep(1.5)

                # Scroll to load more cards until we hit max_jobs or DOM stops growing
                prev_dom_count = 0
                no_growth_rounds = 0
                while len(jobs) < max_jobs and no_growth_rounds < 5:
                    # Collect whatever is currently in the DOM
                    await _collect_cards(page, "rec")

                    # Count how many li cards are now in the DOM
                    all_cards = await page.query_selector_all("li[data-occludable-job-id]")
                    dom_count = len(all_cards)

                    if dom_count == prev_dom_count:
                        no_growth_rounds += 1
                        print(f"  [Scraper] DOM not growing (round {no_growth_rounds}/5, cards={dom_count}, collected={len(jobs)})")
                    else:
                        no_growth_rounds = 0
                        prev_dom_count = dom_count

                    # Scroll by simulating mouse wheel from the last card's position.
                    # scroll_into_view_if_needed() alone is a no-op when the card is already
                    # visible; mouse.wheel() fires the real scroll event LinkedIn's
                    # intersection observer listens to.
                    if all_cards:
                        try:
                            last = all_cards[-1]
                            await last.scroll_into_view_if_needed()
                            bbox = await last.bounding_box()
                            if bbox:
                                cx = bbox["x"] + bbox["width"] / 2
                                cy = bbox["y"] + bbox["height"] / 2
                                await page.mouse.move(cx, cy)
                                await page.mouse.wheel(0, 4000)
                            else:
                                await page.mouse.wheel(0, 4000)
                        except Exception:
                            await page.evaluate(SCROLL_JS)
                    await asyncio.sleep(3)

                print(f"  [Scraper] Recommendations: collected {len(jobs)} jobs.")

            else:
                # Normal search: URL-based pagination with &start=N
                page_index = 1
                start_offset = 0
                while len(jobs) < max_jobs:
                    result = await load_page_and_collect(start_offset, page_index)
                    if result is False:   # login redirect
                        await context.close()
                        return jobs
                    if result == 0:       # truly empty page → no more results
                        print(f"  [Scraper] No new jobs on page {page_index}. Done.")
                        break
                    start_offset += JOBS_PER_PAGE
                    page_index += 1

            if fetch_descriptions:
                for job in jobs:
                    try:
                        print(f"  [Scraper] Fetching description for: {job['title']}...")
                        job_link_selector = f"a[href*='{job['id']}']"
                        try:
                            await page.click(job_link_selector, timeout=5000)
                            await asyncio.sleep(2)
                        except:
                            await page.goto(job["link"])

                        selectors = [
                            ".jobs-description__content",
                            ".show-more-less-html__markup",
                            ".jobs-box__html-content",
                            "#job-details",
                            ".jobs-description-content__text",
                            ".description__text"
                        ]
                        description = ""
                        for attempt in range(3):
                            for selector in selectors:
                                try:
                                    element = await page.query_selector(selector)
                                    if element:
                                        text = await element.inner_text()
                                        if len(text.strip()) > 100:
                                            description = text
                                            break
                                except Exception:
                                    pass
                            if description:
                                break
                            await asyncio.sleep(3)
                            try:
                                panel = await page.query_selector(".jobs-search__job-details--container, .jobs-description")
                                if panel:
                                    await panel.evaluate("el => el.scrollTop += 500")
                                else:
                                    await page.mouse.wheel(0, 500)
                            except:
                                pass

                        if description:
                            job["description"] = description.strip()
                        else:
                            page_text = await page.inner_text("body")
                            job["description"] = page_text if ("About the job" in page_text or "Responsibilities" in page_text) else ""

                    except Exception as e:
                        print(f"  [Scraper] Error fetching description for {job['title']}: {e}")
                        job["description"] = ""
            else:
                print(f"  [Scraper] Skipping description fetch (fetch_descriptions=False). {len(jobs)} jobs ready.")

            await context.close()
            return jobs

    async def _dismiss_apply_modal(self, page):
        try:
            dismiss = await page.query_selector("button[aria-label='Dismiss']")
            if dismiss:
                await dismiss.click()
                await asyncio.sleep(1)
                discard = await page.query_selector("button[data-control-name='discard_application_confirm_btn']")
                if discard:
                    await discard.click()
                    await asyncio.sleep(1)
        except Exception:
            pass

    async def _first_visible_handle(self, page, selectors):
        for selector in selectors:
            try:
                candidates = await page.query_selector_all(selector)
                for candidate in candidates:
                    if await candidate.is_visible():
                        return candidate
            except Exception:
                pass
        return None

    async def _find_apply_button(self, page):
        selectors = [
            ".jobs-s-apply button",                   # primary: jobs detail panel apply container
            "div.jobs-s-apply button",
            "button.jobs-apply-button",
            "button:has-text('Easy Apply')",
            "button:has-text('Apply')",
            "a:has-text('Easy Apply')",
            "a:has-text('Apply')",
        ]
        # Wait up to 8 s for the apply button to appear before starting to scroll
        try:
            await page.wait_for_selector(
                ".jobs-s-apply button, button.jobs-apply-button",
                timeout=8000,
            )
        except Exception:
            pass  # not found yet — try scrolling below

        for _ in range(10):
            btn = await self._first_visible_handle(page, selectors)
            if btn:
                return btn
            await page.mouse.wheel(0, 600)
            await asyncio.sleep(0.8)
        return None

    async def _find_step_button(self, page, labels):
        selectors = [f"button:has-text('{label}')" for label in labels]
        selectors += [f"button[aria-label*='{label}']" for label in labels]
        for _ in range(10):
            btn = await self._first_visible_handle(page, selectors)
            if btn:
                return btn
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

    def _lookup_answer(self, question: str, apply_answers: dict, skill_years: dict) -> str | None:
        """Check config for a known answer before calling the LLM."""
        q = question.lower()
        if "year" in q:
            for skill, years in skill_years.items():
                if skill.lower() in q:
                    return str(years)
        for key, val in apply_answers.items():
            if key.lower() in q:
                return str(val) if val != "" else None
        return None

    async def _try_fill_easy_apply_form(self, page, analyzer=None, apply_answers=None, skill_years=None, personal_info=None):
        """
        Auto-fill visible Easy Apply form fields.
        Checks config (apply_answers / skill_years / personal_info) first, then uses LLM for unknown questions.
        """
        _answers = apply_answers or {}
        _years = skill_years or {}
        _pi = personal_info or {}

        async def get_answer(question: str) -> str | None:
            # 1. Config lookup (apply_answers + skill_years)
            found = self._lookup_answer(question, _answers, _years)
            if found:
                return found
            # 2. Personal info fields
            q = question.lower()
            if any(k in q for k in ["linkedin", "linkedin profile", "linkedin url"]):
                return _pi.get("linkedin_url", "")
            if any(k in q for k in ["github", "github url", "github profile"]):
                return _pi.get("github_url", "")
            if any(k in q for k in ["website", "portfolio", "personal url", "personal site"]):
                return _pi.get("website", "")
            if any(k in q for k in ["phone", "mobile", "cell"]):
                return _pi.get("phone", "")
            if "email" in q:
                return _pi.get("email", "")
            if any(k in q for k in ["first name", "firstname", "given name"]):
                return _pi.get("first_name", "")
            if any(k in q for k in ["last name", "lastname", "surname"]):
                return _pi.get("last_name", "")
            # 3. LLM for everything else
            if analyzer:
                return await analyzer.answer_form_question(question)
            return None

        try:
            # --- Radio buttons / fieldset Yes/No questions ---
            for fieldset in await page.query_selector_all("fieldset"):
                legend = await fieldset.query_selector("legend")
                if not legend:
                    continue
                question_text = (await legend.inner_text()).strip()

                answer = await get_answer(question_text)
                if not answer:
                    q_lower = question_text.lower()
                    # Work authorization fallback
                    auth_kws = ["authorized", "eligible", "citizen", "right to work", "legally", "permit"]
                    if any(kw in q_lower for kw in auth_kws):
                        answer = "yes"
                    # Education level fallback: PhD/doctorate → No, lower degrees → Yes
                    elif any(kw in q_lower for kw in ["doctor of philosophy", "phd", "doctorate"]):
                        answer = "no"
                    elif any(kw in q_lower for kw in ["master", "bachelor", "undergraduate"]) and "level of education" in q_lower:
                        answer = "yes"
                    # Sponsorship fallback: assume no sponsorship needed
                    elif any(kw in q_lower for kw in ["sponsorship", "visa sponsor"]):
                        answer = "no"

                if answer:
                    for radio in await fieldset.query_selector_all("input[type='radio']"):
                        label_text = await radio.evaluate(
                            "el => (el.labels && el.labels[0] ? el.labels[0].innerText : '').toLowerCase()"
                        )
                        if answer.lower() in label_text:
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
                    aria_label = (await inp.get_attribute("aria-label") or "").strip()
                    placeholder = (await inp.get_attribute("placeholder") or "").strip()
                    question_text = aria_label or placeholder
                    if not question_text:
                        continue
                    answer = await get_answer(question_text)
                    # Fallback for unanswered numeric / years-of-experience fields:
                    # leaving them blank causes form validation to block the Next button.
                    if not answer:
                        q_lower = question_text.lower()
                        inp_type = (await inp.get_attribute("type") or "text").lower()
                        if "year" in q_lower or inp_type == "number":
                            answer = "1"  # safe default: 1 year for unknown skills
                    if answer:
                        await inp.fill(answer)
                        print(f"  [AutoApply] Filled '{question_text[:60]}' -> '{answer}'")
                except Exception:
                    pass

            # --- Native <select> dropdowns ---
            for sel in await page.query_selector_all("select"):
                try:
                    if not await sel.is_visible():
                        continue
                    aria_label = (await sel.get_attribute("aria-label") or "").strip()
                    if not aria_label:
                        continue
                    answer = await get_answer(aria_label)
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
            print(f"  [AutoApply] Form fill warning: {e}")

    async def _try_fill_external_form(self, page, personal_info, apply_answers, skill_years, cv_path=None, analyzer=None):
        """Fill a generic external ATS form (Greenhouse, Lever, Workday, etc.)."""
        pi = personal_info or {}
        _answers = apply_answers or {}
        _years = skill_years or {}

        async def get_answer(question: str) -> str | None:
            found = self._lookup_answer(question, _answers, _years)
            if found:
                return found
            q = question.lower()
            if any(k in q for k in ["first name", "firstname", "given name"]):
                return pi.get("first_name", "")
            if any(k in q for k in ["last name", "lastname", "surname", "family name"]):
                return pi.get("last_name", "")
            if any(k in q for k in ["full name", "your name", "legal name"]):
                return f"{pi.get('first_name','')} {pi.get('last_name','')}".strip()
            if "email" in q:
                return pi.get("email", "")
            if any(k in q for k in ["phone", "mobile", "cell"]):
                return pi.get("phone", "")
            if "linkedin" in q:
                return pi.get("linkedin_url", "")
            if "github" in q:
                return pi.get("github_url", "")
            if any(k in q for k in ["website", "portfolio", "personal url"]):
                return pi.get("website", "")
            if analyzer:
                return await analyzer.answer_form_question(question)
            return None

        try:
            # --- Text / email / tel inputs ---
            for inp in await page.query_selector_all(
                "input[type='text'], input[type='email'], input[type='tel'], input[type='number'], input[type='url']"
            ):
                try:
                    if not await inp.is_visible():
                        continue
                    if (await inp.input_value()).strip():
                        continue
                    aria = (await inp.get_attribute("aria-label") or "").strip()
                    ph = (await inp.get_attribute("placeholder") or "").strip()
                    nm = (await inp.get_attribute("name") or "").strip()
                    id_ = (await inp.get_attribute("id") or "").strip()
                    question = aria or ph or nm or id_
                    if not question:
                        continue
                    answer = await get_answer(question)
                    if answer:
                        await inp.fill(str(answer))
                        print(f"  [ExtApply] Filled '{question[:50]}' -> '{str(answer)[:30]}'")
                except Exception:
                    pass

            # --- Textareas (cover letter, etc.) ---
            for ta in await page.query_selector_all("textarea"):
                try:
                    if not await ta.is_visible():
                        continue
                    if (await ta.input_value()).strip():
                        continue
                    aria = (await ta.get_attribute("aria-label") or "").strip()
                    ph = (await ta.get_attribute("placeholder") or "").strip()
                    question = aria or ph
                    if not question:
                        continue
                    if analyzer:
                        answer = await analyzer.answer_form_question(question)
                        if answer:
                            await ta.fill(answer)
                            print(f"  [ExtApply] Filled textarea '{question[:50]}'")
                except Exception:
                    pass

            # --- Radio / fieldset Yes-No ---
            for fieldset in await page.query_selector_all("fieldset"):
                try:
                    legend = await fieldset.query_selector("legend")
                    if not legend:
                        continue
                    question = (await legend.inner_text()).strip()
                    answer = await get_answer(question)
                    if not answer:
                        q = question.lower()
                        if any(k in q for k in ["authorized", "eligible", "right to work", "legally", "permit"]):
                            answer = "yes"
                        elif any(k in q for k in ["doctor of philosophy", "phd", "doctorate"]):
                            answer = "no"
                        elif any(k in q for k in ["sponsorship", "visa sponsor"]):
                            answer = "no"
                    if answer:
                        for radio in await fieldset.query_selector_all("input[type='radio']"):
                            label_text = await radio.evaluate(
                                "el => (el.labels && el.labels[0] ? el.labels[0].innerText : '').toLowerCase()"
                            )
                            if answer.lower() in label_text:
                                if not await radio.is_checked():
                                    await radio.click()
                                break
                except Exception:
                    pass

            # --- Select dropdowns ---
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

            # --- Resume file upload ---
            if cv_path and os.path.exists(cv_path):
                for file_inp in await page.query_selector_all("input[type='file']"):
                    try:
                        if not await file_inp.is_visible():
                            continue
                        accept = (await file_inp.get_attribute("accept") or "").lower()
                        if accept and "pdf" not in accept and "doc" not in accept and "*" not in accept:
                            continue
                        await file_inp.set_input_files(cv_path)
                        print(f"  [ExtApply] Uploaded CV: {cv_path}")
                        await asyncio.sleep(1)
                        break
                    except Exception as e:
                        print(f"  [ExtApply] CV upload error: {e}")

            # --- Vision fallback: screenshot → gemma4 decides what to fill/click ---
            if analyzer and getattr(analyzer, "vision_model", None):
                try:
                    screenshot = await page.screenshot()
                    instructions = await analyzer.analyze_screenshot(
                        screenshot,
                        "Look at this job application form. List each visible unfilled field and "
                        "the exact value I should type into it based on the candidate's CV. "
                        "Also say which button to click to proceed. Be very concise."
                    )
                    if instructions:
                        print(f"  [Vision] Instructions: {instructions[:200]}")
                        # Re-run text fill in case vision revealed new context
                        # (vision output is logged; human can review for now)
                except Exception as e:
                    print(f"  [Vision] Screenshot analysis error: {e}")

        except Exception as e:
            print(f"  [ExtApply] Form fill warning: {e}")

    async def auto_apply_to_jobs(self, jobs, max_per_run=2, easy_apply_only=False, analyzer=None, apply_answers=None, skill_years=None, personal_info=None, cv_path=None):
        applied = 0
        attempted = 0
        skipped = 0
        applied_job_ids = []

        async with async_playwright() as p:
            context = await self._launch_context(p)
            page = await context.new_page()

            if self.email and self.password:
                logged_in = await self.login(page)
                if not logged_in:
                    print("  [AutoApply] Could not confirm login. Skipping auto-apply this run.")
                    await context.close()
                    return {
                        "attempted": attempted,
                        "applied": applied,
                        "skipped": len(jobs),
                        "applied_job_ids": applied_job_ids,
                    }

            max_allowed = max_per_run if max_per_run and max_per_run > 0 else len(jobs)
            manual_apply_links = []  # non-Easy-Apply jobs — returned for Telegram notification

            for job in jobs:
                if applied >= max_allowed:
                    break

                attempted += 1
                title = job.get('title', 'Unknown')
                print(f"  [AutoApply] Checking: {title} at {job.get('company')}")

                # Jobs from Indeed/external sources — open the link for manual apply
                if job.get("source") != "linkedin":
                    print(f"  [AutoApply] Non-LinkedIn job ({job.get('source','?')}), queuing for manual.")
                    manual_apply_links.append(job)
                    skipped += 1
                    continue

                try:
                    # Skip non-Easy-Apply jobs when easy_apply_only is set
                    if easy_apply_only and not job.get("easy_apply", False):
                        print(f"  [AutoApply] Not Easy Apply — skipping: {title}")
                        skipped += 1
                        continue

                    await page.goto(job["link"], wait_until="domcontentloaded")
                    await asyncio.sleep(2)

                    apply_btn = await self._find_apply_button(page)
                    if not apply_btn:
                        print(f"  [AutoApply] No apply button found for: {title} — queuing for manual apply.")
                        manual_apply_links.append(job)
                        skipped += 1
                        continue

                    btn_text = ((await apply_btn.inner_text()) or "").strip().lower()
                    is_easy = "easy apply" in btn_text

                    # Double-check: if easy_apply_only and the actual button isn't Easy Apply, skip
                    if easy_apply_only and not is_easy:
                        print(f"  [AutoApply] Button is not Easy Apply — skipping: {title}")
                        skipped += 1
                        continue

                    await apply_btn.click()
                    await asyncio.sleep(2)

                    did_submit = False

                    if not is_easy:
                        # External apply: button opens a new tab with the company's career page
                        print(f"  [AutoApply] External apply for: {title}")
                        try:
                            ext_page = None
                            # Wait briefly for a new tab to open
                            for _ in range(5):
                                if len(context.pages) > 1:
                                    ext_page = context.pages[-1]
                                    break
                                await asyncio.sleep(0.5)

                            if ext_page is None:
                                ext_page = page  # navigated in the same tab

                            await ext_page.wait_for_load_state("domcontentloaded", timeout=15000)
                            await asyncio.sleep(1.5)

                            # Fill the external form
                            await self._try_fill_external_form(
                                ext_page, personal_info, apply_answers, skill_years, cv_path, analyzer
                            )
                            await asyncio.sleep(1)

                            # Try to submit — cover common ATS submit button labels
                            ext_submit = await self._find_step_button(ext_page, [
                                "Submit application", "Submit Application",
                                "Submit", "Apply Now", "Apply",
                                "Send application", "Send Application",
                            ])
                            if ext_submit:
                                await ext_submit.click()
                                await asyncio.sleep(2)
                                applied += 1
                                applied_job_ids.append(job.get("id"))
                                did_submit = True
                                print(f"  [AutoApply] External submitted: {title}")
                            else:
                                print(f"  [AutoApply] No submit button found on external form — queuing manual: {title}")
                                manual_apply_links.append(job)

                            # Close the external tab if one was opened
                            if ext_page != page:
                                try:
                                    await ext_page.close()
                                except Exception:
                                    pass
                        except Exception as e:
                            print(f"  [AutoApply] External apply error: {e}")
                            manual_apply_links.append(job)

                    else:
                        # Easy Apply — LinkedIn's built-in multi-step form
                        async def _click_step_btn(labels):
                            """Re-query and click a step button by label — avoids stale handles."""
                            btn = await self._find_step_button(page, labels)
                            if btn:
                                try:
                                    await btn.click()
                                    return True
                                except Exception:
                                    # Handle went stale — try once more with a fresh query
                                    await asyncio.sleep(0.5)
                                    btn2 = await self._find_step_button(page, labels)
                                    if btn2:
                                        await btn2.click()
                                        return True
                            return False

                        for step in range(1, 12):
                            await self._try_fill_easy_apply_form(page, analyzer, apply_answers, skill_years, personal_info)
                            await asyncio.sleep(1)

                            # Check buttons in priority order — re-query fresh each step
                            submit_btn = await self._find_step_button(page, ["Submit application", "Submit"])
                            if submit_btn:
                                try:
                                    await submit_btn.click()
                                except Exception:
                                    await asyncio.sleep(0.5)
                                    s2 = await self._find_step_button(page, ["Submit application", "Submit"])
                                    if s2:
                                        await s2.click()
                                await asyncio.sleep(2)
                                try:
                                    done_btn = await page.query_selector("button[aria-label='Dismiss']")
                                    if done_btn:
                                        await done_btn.click()
                                except Exception:
                                    pass
                                applied += 1
                                applied_job_ids.append(job.get("id"))
                                did_submit = True
                                print(f"  [AutoApply] Easy Apply submitted at step {step}.")
                                break

                            clicked = await _click_step_btn(["Review your application", "Review"])
                            if clicked:
                                print(f"  [AutoApply] Clicking Review (step {step})...")
                                await asyncio.sleep(2)
                                continue

                            clicked = await _click_step_btn(["Continue to next step", "Next"])
                            if clicked:
                                print(f"  [AutoApply] Clicking Next (step {step})...")
                                await asyncio.sleep(2)
                                continue

                            print("  [AutoApply] No Next/Review/Submit button found (custom form or validation).")
                            try:
                                errors = await page.query_selector_all(".artdeco-inline-feedback__message, [role='alert']")
                                if errors:
                                    for err in errors:
                                        err_text = (await err.inner_text()).strip()
                                        if err_text:
                                            print(f"  [AutoApply] Validation error: {err_text}")
                            except Exception:
                                pass
                            # Queue for manual apply so user gets a Telegram notification
                            manual_apply_links.append(job)
                            break

                    if not did_submit:
                        skipped += 1

                    await self._dismiss_apply_modal(page)
                except Exception as e:
                    print(f"  [AutoApply] Error: {e}")
                    skipped += 1

            await context.close()

        return {
            "attempted": attempted,
            "applied": applied,
            "skipped": skipped,
            "applied_job_ids": applied_job_ids,
            "manual_apply": manual_apply_links,
        }

    async def get_company_contacts(self, company_name):
        """
        Generates a search link for recruiters/employees at the company.
        In a more advanced version, this could actually browse the company's 
        people page and extract names.
        """
        query = urllib.parse.quote(f"{company_name} HR recruitment")
        search_url = f"https://www.linkedin.com/search/results/people/?keywords={query}"
        
        return [
            {
                "name": f"View recruiters for {company_name}",
                "profile_link": search_url
            }
        ]

