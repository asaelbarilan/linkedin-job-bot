import asyncio
import os
import re
from playwright.async_api import async_playwright
import urllib.parse

from account_credentials import AccountCredentialStore, password_policy_gaps
from external_apply import (
    DEFAULT_SUPPORTED_PROVIDERS,
    ExternalApplyOutcome,
    detect_ats_provider,
    normalize_submit_mode,
    review_screenshot_path,
    safe_filename,
)

# Persistent browser profile directory — saves cookies between runs so login is only needed once.
BROWSER_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser_data")

class LinkedInScraper:
    def __init__(self, email, password):
        self.email = email
        self.password = password

    @staticmethod
    def _safe_browser_error(error):
        """Redact password values from browser diagnostics and cap their size."""
        text = str(error or "")
        text = re.sub(
            r'(<input\b[^>]*\btype=["\']password["\'][^>]*\bvalue=["\'])'
            r'[^"\']*(["\'])',
            r"\1[REDACTED]\2",
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r'(\bpassword\b\s*[:=]\s*)("[^"]*"|\'[^\']*\'|[^\s,;]+)',
            r"\1[REDACTED]",
            text,
            flags=re.IGNORECASE,
        )
        if len(text) > 1200:
            text = text[:1200] + "…"
        return text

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

    async def fetch_job_details(self, job_url):
        """Fetch one LinkedIn posting for the manual URL evaluation workflow."""
        match = re.search(r"/jobs/view/(\d+)", job_url or "")
        if not match:
            raise ValueError("Expected a LinkedIn URL containing /jobs/view/<job-id>")
        job_id = match.group(1)

        async with async_playwright() as p:
            context = await self._launch_context(p)
            page = await context.new_page()
            try:
                if self.email and self.password:
                    logged_in = await self.login(page)
                    if not logged_in:
                        raise RuntimeError(
                            "LinkedIn login was not confirmed. Complete login in "
                            "the browser window and run the command again."
                        )

                await page.goto(
                    job_url, wait_until="domcontentloaded", timeout=30000
                )
                await asyncio.sleep(2)

                async def first_text(selectors):
                    for selector in selectors:
                        try:
                            element = await page.query_selector(selector)
                            if element:
                                value = " ".join((await element.inner_text()).split())
                                if value:
                                    return value
                        except Exception:
                            pass
                    return ""

                title = await first_text(
                    [
                        ".job-details-jobs-unified-top-card__job-title h1",
                        ".job-details-jobs-unified-top-card__job-title",
                        ".top-card-layout__title",
                        "h1",
                    ]
                )
                company = await first_text(
                    [
                        ".job-details-jobs-unified-top-card__company-name a",
                        ".job-details-jobs-unified-top-card__company-name",
                        ".topcard__org-name-link",
                        ".topcard__flavor",
                    ]
                )
                location = await first_text(
                    [
                        ".job-details-jobs-unified-top-card__tertiary-description-container span",
                        ".job-details-jobs-unified-top-card__primary-description-container",
                        ".topcard__flavor--bullet",
                    ]
                )

                async def meta_content(selector):
                    try:
                        element = await page.query_selector(selector)
                        return (
                            (await element.get_attribute("content") or "").strip()
                            if element
                            else ""
                        )
                    except Exception:
                        return ""

                og_title = await meta_content("meta[property='og:title']")
                og_description = await meta_content(
                    "meta[property='og:description']"
                )
                document_title = await page.title()
                if not title and og_title:
                    # LinkedIn commonly formats this as "Role | Company | LinkedIn".
                    title = og_title.split("|", 1)[0].strip()
                if not company and og_title:
                    title_parts = [part.strip() for part in og_title.split("|")]
                    if len(title_parts) >= 2:
                        company = title_parts[1]
                if not title and document_title:
                    title = document_title.split("|", 1)[0].strip()
                if not company and document_title:
                    title_parts = [
                        part.strip() for part in document_title.split("|")
                    ]
                    if len(title_parts) >= 2:
                        company = title_parts[1]

                description = ""
                description_selectors = [
                    ".jobs-description__content",
                    ".show-more-less-html__markup",
                    ".jobs-box__html-content",
                    "#job-details",
                    ".jobs-description-content__text",
                    ".description__text",
                ]
                for _attempt in range(3):
                    for selector in description_selectors:
                        try:
                            element = await page.query_selector(selector)
                            if element:
                                candidate = (await element.inner_text()).strip()
                                if len(candidate) > 100:
                                    description = candidate
                                    break
                        except Exception:
                            pass
                    if description:
                        break
                    await page.mouse.wheel(0, 650)
                    await asyncio.sleep(2)

                if not description:
                    body = await page.inner_text("body")
                    if len(body) > 300:
                        description = body
                if len(description) < 100 and len(og_description) > 100:
                    description = og_description
                if not title or not company or len(description) < 100:
                    print(
                        "  [Scraper] Direct job extraction diagnostics: "
                        f"url={page.url} page_title={document_title!r} "
                        f"title={title!r} company={company!r} "
                        f"location={location!r} description_chars={len(description)} "
                        f"og_title={og_title!r} og_description_chars={len(og_description)}"
                    )
                    raise RuntimeError(
                        "Could not extract the complete LinkedIn posting. "
                        "LinkedIn may be showing a login, checkpoint, or expired job page."
                    )

                easy_apply = False
                try:
                    for button in await page.query_selector_all("button"):
                        label = " ".join((await button.inner_text()).split()).lower()
                        if "easy apply" in label:
                            easy_apply = True
                            break
                except Exception:
                    pass

                return {
                    "id": job_id,
                    "title": title,
                    "company": company,
                    "location": location,
                    "description": description,
                    "link": job_url,
                    "source": "linkedin",
                    "easy_apply": easy_apply,
                }
            finally:
                await context.close()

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
            ".job-details-jobs-unified-top-card__container .jobs-s-apply button",
            ".job-details-jobs-unified-top-card__container button.jobs-apply-button",
            ".jobs-unified-top-card .jobs-s-apply button",
            ".jobs-unified-top-card button.jobs-apply-button",
            ".jobs-s-apply button",
            "div.jobs-s-apply button",
            "button.jobs-apply-button",
            "main .top-card-layout__cta",
            "main button[data-tracking-control-name*='apply']",
            "main a[data-tracking-control-name*='apply']",
        ]
        # Apply belongs to the active job's top card. Never scroll through the
        # recommendations carousel looking for it.
        try:
            await page.wait_for_selector(
                (
                    ".jobs-s-apply button, button.jobs-apply-button, "
                    "main .top-card-layout__cta, "
                    "main [data-tracking-control-name*='apply']"
                ),
                timeout=10000,
            )
        except Exception:
            pass

        btn = await self._first_visible_handle(page, selectors)
        if btn:
            text = " ".join(((await btn.inner_text()) or "").split()).lower()
            aria = (
                await btn.get_attribute("aria-label") or ""
            ).strip().lower()
            if "apply" in text or "apply" in aria:
                return btn

        for container_selector in (
            ".job-details-jobs-unified-top-card__container",
            ".jobs-unified-top-card",
            "main",
        ):
            try:
                container = await page.query_selector(container_selector)
                if not container:
                    continue
                for candidate in await container.query_selector_all(
                    "button, a[role='button'], a"
                ):
                    if not await candidate.is_visible():
                        continue
                    text = " ".join(
                        ((await candidate.inner_text()) or "").split()
                    ).lower()
                    if text in {"apply", "easy apply"}:
                        return candidate
            except Exception:
                pass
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

    async def _try_upload_resume(self, page, cv_path, log_prefix="AutoApply"):
        """Upload the selected CV to a visible or hidden resume file input."""
        if not cv_path:
            return False
        resolved_path = os.path.abspath(cv_path)
        if not os.path.isfile(resolved_path):
            print(f"  [{log_prefix}] CV not found: {resolved_path}")
            return False

        try:
            inputs = await page.query_selector_all("input[type='file']")
            for file_inp in inputs:
                try:
                    accept = (await file_inp.get_attribute("accept") or "").lower()
                    name = (await file_inp.get_attribute("name") or "").lower()
                    input_id = (await file_inp.get_attribute("id") or "").lower()
                    aria = (await file_inp.get_attribute("aria-label") or "").lower()
                    marker = " ".join([accept, name, input_id, aria])
                    is_document_input = any(
                        term in marker
                        for term in (
                            "resume", "curriculum", "cv", ".pdf", "application/pdf",
                            ".doc", "msword", "officedocument",
                        )
                    )
                    # Some ATS pages expose a single unlabeled input for the resume.
                    if not is_document_input and (len(inputs) != 1 or accept):
                        continue
                    if accept and not any(
                        term in accept
                        for term in ("pdf", "doc", "msword", "officedocument", "*")
                    ):
                        continue

                    current = (await file_inp.input_value() or "").strip()
                    if current and os.path.basename(current).lower() == os.path.basename(resolved_path).lower():
                        return True
                    await file_inp.set_input_files(resolved_path)
                    print(f"  [{log_prefix}] Uploaded CV: {resolved_path}")
                    await asyncio.sleep(1)
                    return True
                except Exception as e:
                    print(f"  [{log_prefix}] CV upload error: {e}")
        except Exception as e:
            print(f"  [{log_prefix}] Could not inspect file inputs: {e}")
        return False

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
            await self._try_upload_resume(page, cv_path, "ExtApply")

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

    async def _external_field_question(self, control):
        """Get the human-visible question/label for an ATS form control."""
        try:
            value = await control.evaluate(
                """
                el => {
                  const clean = value => (value || '').replace(/\\s+/g, ' ').trim();
                  const direct = [
                    el.getAttribute('aria-label'),
                    el.getAttribute('placeholder'),
                  ].map(clean).find(Boolean);
                  if (direct) return direct;

                  if (el.labels && el.labels.length) {
                    const labelled = clean(
                      Array.from(el.labels).map(label => label.innerText).join(' ')
                    );
                    if (labelled) return labelled;
                  }

                  const wrapper = el.closest(
                    'fieldset, .field, .form-field, .application-question, ' +
                    '[data-testid*="field"], [class*="question"]'
                  );
                  if (wrapper) {
                    const label = wrapper.querySelector(
                      'legend, label, [class*="label"]'
                    );
                    if (label && clean(label.innerText)) return clean(label.innerText);
                  }

                  return clean(el.getAttribute('name') || el.getAttribute('id'));
                }
                """
            )
            return (value or "").strip()
        except Exception:
            return ""

    async def _external_answer(
        self,
        question,
        personal_info,
        apply_answers,
        skill_years,
        analyzer,
    ):
        """Answer only from configured facts, then the optional form model."""
        found = self._lookup_answer(
            question, apply_answers or {}, skill_years or {}
        )
        if found:
            return found

        pi = personal_info or {}
        q = (question or "").lower()
        mappings = (
            (("first name", "firstname", "given name"), "first_name"),
            (("last name", "lastname", "surname", "family name"), "last_name"),
            (("email",), "email"),
            (("phone", "mobile", "cell"), "phone"),
            (("linkedin",), "linkedin_url"),
            (("github",), "github_url"),
            (("website", "portfolio", "personal url"), "website"),
            (("city", "current location"), "city"),
            (("country", "country of residence"), "country"),
            (("professional title", "current title"), "professional_title"),
        )
        if any(key in q for key in ("full name", "legal name", "your name")):
            return f"{pi.get('first_name', '')} {pi.get('last_name', '')}".strip()
        for markers, key in mappings:
            if any(marker in q for marker in markers):
                return str(pi.get(key, "") or "")
        if analyzer:
            return await analyzer.answer_form_question(question)
        return None

    async def _external_form_root(self, page):
        """Find a real application form, excluding header/search forms."""
        control_selector = (
            "input:not([type='hidden']):not([type='submit']):not([type='button'])"
            ":not([type='search']), textarea, select"
        )
        contexts = [page]
        try:
            contexts.extend(
                frame for frame in page.frames if frame != page.main_frame
            )
        except Exception:
            pass
        for context in contexts:
            try:
                roots = await context.query_selector_all(
                    "form, [role='form']"
                )
            except Exception:
                continue
            for root in roots:
                try:
                    controls = await root.query_selector_all(control_selector)
                    visible_controls = 0
                    has_application_signal = False
                    for control in controls:
                        control_type = (
                            await control.get_attribute("type") or ""
                        ).lower()
                        if control_type == "file":
                            has_application_signal = True
                        if (
                            await control.get_attribute("required") is not None
                            or (
                                await control.get_attribute("aria-required")
                                or ""
                            ).lower()
                            == "true"
                        ):
                            has_application_signal = True
                        if control_type == "file" or await control.is_visible():
                            visible_controls += 1

                    marker = " ".join(
                        [
                            await root.get_attribute("id") or "",
                            await root.get_attribute("class") or "",
                            await root.get_attribute("action") or "",
                            await root.get_attribute("aria-label") or "",
                        ]
                    ).lower()
                    if any(
                        word in marker
                        for word in (
                            "apply",
                            "application",
                            "candidate",
                            "career",
                            "job",
                        )
                    ):
                        has_application_signal = True

                    if visible_controls >= 2 or (
                        visible_controls >= 1 and has_application_signal
                    ):
                        return root
                except Exception:
                    pass
        return None

    async def _fill_external_step(
        self,
        page,
        personal_info,
        apply_answers,
        skill_years,
        cv_path,
        analyzer,
    ):
        """Fill the controls visible on one ATS step."""
        report = {"controls_seen": 0, "filled": 0, "resume_uploaded": False}
        root = await self._external_form_root(page)
        if root is None:
            return report
        selector = (
            "input[type='text'], input[type='email'], input[type='tel'], "
            "input[type='number'], input[type='url'], textarea"
        )
        for control in await root.query_selector_all(selector):
            try:
                if not await control.is_visible():
                    continue
                report["controls_seen"] += 1
                if (await control.input_value() or "").strip():
                    continue
                question = await self._external_field_question(control)
                answer = await self._external_answer(
                    question,
                    personal_info,
                    apply_answers,
                    skill_years,
                    analyzer,
                )
                if answer not in (None, ""):
                    await control.fill(str(answer))
                    report["filled"] += 1
                    print(
                        f"  [ExtApply] Filled '{question[:50]}' -> "
                        f"'{str(answer)[:30]}'"
                    )
            except Exception:
                pass

        for fieldset in await root.query_selector_all("fieldset"):
            try:
                radios = await fieldset.query_selector_all("input[type='radio']")
                if not radios:
                    continue
                report["controls_seen"] += 1
                legend = await fieldset.query_selector("legend")
                question = (
                    (await legend.inner_text()).strip()
                    if legend
                    else await self._external_field_question(radios[0])
                )
                answer = await self._external_answer(
                    question,
                    personal_info,
                    apply_answers,
                    skill_years,
                    analyzer,
                )
                if not answer:
                    continue
                normalized_answer = str(answer).strip().lower()
                for radio in radios:
                    label_text = await self._external_field_question(radio)
                    if normalized_answer in label_text.lower():
                        if not await radio.is_checked():
                            await radio.click()
                            report["filled"] += 1
                        break
            except Exception:
                pass

        for select in await root.query_selector_all("select"):
            try:
                if not await select.is_visible():
                    continue
                report["controls_seen"] += 1
                if (await select.input_value() or "").strip():
                    continue
                question = await self._external_field_question(select)
                answer = await self._external_answer(
                    question,
                    personal_info,
                    apply_answers,
                    skill_years,
                    analyzer,
                )
                if not answer:
                    continue
                try:
                    await select.select_option(label=str(answer))
                except Exception:
                    await select.select_option(value=str(answer))
                report["filled"] += 1
            except Exception:
                pass

        for checkbox in await root.query_selector_all("input[type='checkbox']"):
            try:
                if not await checkbox.is_visible() or await checkbox.is_checked():
                    continue
                report["controls_seen"] += 1
                question = await self._external_field_question(checkbox)
                answer = await self._external_answer(
                    question,
                    personal_info,
                    apply_answers,
                    skill_years,
                    analyzer,
                )
                if str(answer or "").strip().lower() in {
                    "yes",
                    "true",
                    "agree",
                    "accepted",
                    "accept",
                }:
                    await checkbox.check()
                    report["filled"] += 1
            except Exception:
                pass

        file_inputs = await root.query_selector_all("input[type='file']")
        report["controls_seen"] += len(file_inputs)
        report["resume_uploaded"] = await self._try_upload_resume(
            root, cv_path, "ExtApply"
        )
        return report

    async def _active_account_root(self, page):
        """Scope credential entry to the active modal instead of covered forms."""
        selectors = (
            "[role='dialog'][aria-modal='true']",
            "[aria-modal='true']",
            "[role='dialog']",
        )
        for selector in selectors:
            try:
                candidates = await page.query_selector_all(selector)
                for candidate in reversed(candidates):
                    if await candidate.is_visible():
                        return candidate
            except Exception:
                pass

        # Apple Account authentication is commonly rendered inside an iframe.
        # Frames expose the same query API needed by the credential handler.
        try:
            for frame in reversed(page.frames):
                if frame == page.main_frame:
                    continue
                controls = await frame.query_selector_all(
                    (
                        "input[type='email'], input[type='password'], "
                        "input[autocomplete='username'], input[type='text']"
                    )
                )
                for control in controls:
                    if await control.is_visible():
                        return frame
        except Exception:
            pass
        return page

    @staticmethod
    def _is_account_creation_screen(current_url, body_text):
        """Distinguish Workday sign-in pages from account-creation modals."""
        login_route = bool(
            re.search(r"/login(?:[/?#]|$)", (current_url or "").lower())
        )
        lowered_body = (body_text or "").lower()
        return not login_route and (
            "create account" in lowered_body
            or "verify new password" in lowered_body
        )

    async def _handle_account_screen(
        self,
        page,
        provider,
        credential_store,
        settings,
    ):
        """Fill an ATS sign-in/account screen without exposing credentials."""
        current_url = page.url or ""
        try:
            body_text = ((await page.inner_text("body")) or "").lower()
        except Exception:
            body_text = ""

        account_root = await self._active_account_root(page)
        if account_root is not page:
            try:
                if getattr(account_root, "url", None) is not None:
                    root_text = await account_root.inner_text("body")
                else:
                    root_text = await account_root.inner_text()
                body_text = f"{body_text}\n{root_text}".lower()
            except Exception:
                pass

        if any(
            marker in body_text
            for marker in (
                "verify your account before you sign in",
                "account may need verification",
                "resend account verification",
            )
        ):
            return {
                "status": "blocked",
                "reason": (
                    "Workday created the account but requires email "
                    "verification before sign-in. Verify the account from "
                    "the email Workday sent, then rerun the application."
                ),
            }
        if (
            "apple account has been locked" in body_text
            or "unlock your account before signing in" in body_text
        ):
            return {
                "status": "blocked",
                "reason": (
                    "Apple reports that the configured Apple Account is "
                    "locked for security reasons. Unlock it manually, then "
                    "rerun the application."
                ),
            }

        password_inputs = []
        for control in await account_root.query_selector_all(
            "input[type='password']"
        ):
            try:
                if await control.is_visible():
                    password_inputs.append(control)
            except Exception:
                pass

        workday_login_route = (
            provider == "workday"
            and bool(re.search(r"/login(?:[/?#]|$)", current_url.lower()))
        )
        if workday_login_route and not password_inputs:
            try:
                await page.wait_for_selector(
                    "input[type='password']",
                    state="visible",
                    timeout=8000,
                )
            except Exception:
                pass
            account_root = await self._active_account_root(page)
            for control in await account_root.query_selector_all(
                "input[type='password']"
            ):
                try:
                    if await control.is_visible():
                        password_inputs.append(control)
                except Exception:
                    pass

        apple_auth = "idmsa.apple.com" in current_url.lower()
        account_words = any(
            marker in body_text
            for marker in (
                "create account",
                "sign in",
                "log in",
                "verify new password",
            )
        )
        account_route = (
            "/apply/" in current_url.lower() and account_words
        ) or workday_login_route
        if not password_inputs and not apple_auth and not account_route:
            return {"status": "unavailable"}

        if credential_store is None:
            return {
                "status": "blocked",
                "reason": (
                    f"{provider.capitalize()} requires an applicant account, "
                    "but no runtime credential store is available."
                ),
            }
        credential = credential_store.get(provider, current_url)
        if credential is None:
            return {
                "status": "blocked",
                "reason": (
                    f"No local credentials are configured for {provider} "
                    "or this ATS tenant."
                ),
            }

        create_screen = self._is_account_creation_screen(
            current_url, body_text
        )
        if create_screen and not settings.get("allow_account_creation", False):
            return {
                "status": "blocked",
                "reason": (
                    "This ATS requires creating an account, and automatic "
                    "account creation is disabled."
                ),
            }
        if (
            not create_screen
            and not settings.get("allow_account_sign_in", False)
        ):
            return {
                "status": "blocked",
                "reason": (
                    "This ATS requires account sign-in, and automatic sign-in "
                    "is disabled."
                ),
            }
        if create_screen and provider == "workday":
            policy_gaps = password_policy_gaps(credential.password)
            if policy_gaps:
                return {
                    "status": "blocked",
                    "reason": (
                        "The configured Workday password is missing: "
                        + ", ".join(policy_gaps)
                        + ". The password value was not logged."
                    ),
                }

        email_filled = False
        email_selectors = (
            "input[type='email']",
            "input[autocomplete='username']",
            "input[name*='email' i]",
            "input[id*='email' i]",
            "input[type='text']",
        )
        for selector in email_selectors:
            for control in await account_root.query_selector_all(selector):
                try:
                    if not await control.is_visible():
                        continue
                    question = (
                        await self._external_field_question(control)
                    ).lower()
                    marker = " ".join(
                        [
                            question,
                            await control.get_attribute("name") or "",
                            await control.get_attribute("id") or "",
                            await control.get_attribute("autocomplete") or "",
                        ]
                    ).lower()
                    if not any(
                        token in marker
                        for token in (
                            "email",
                            "username",
                            "apple account",
                            "phone number",
                        )
                    ):
                        continue
                    if not (await control.input_value() or "").strip():
                        await control.fill(credential.email)
                        if apple_auth:
                            await control.press("Tab")
                            await asyncio.sleep(0.4)
                            if not (
                                await control.input_value() or ""
                            ).strip():
                                await control.click()
                                await control.type(
                                    credential.email, delay=25
                                )
                                await control.press("Tab")
                                await asyncio.sleep(0.4)
                    email_filled = bool(
                        (await control.input_value() or "").strip()
                    )
                    break
                except Exception:
                    pass
            if email_filled:
                break

        for control in password_inputs:
            try:
                if not (await control.input_value() or ""):
                    await control.fill(credential.password)
            except Exception:
                pass

        acknowledgement_required = False
        for checkbox in await account_root.query_selector_all(
            "input[type='checkbox']"
        ):
            try:
                if not await checkbox.is_visible() or await checkbox.is_checked():
                    continue
                question = (
                    await self._external_field_question(checkbox)
                ).lower()
                if any(
                    marker in question
                    for marker in (
                        "acknowledge",
                        "privacy",
                        "candidate home",
                        "terms",
                    )
                ):
                    acknowledgement_required = True
                    if settings.get(
                        "accept_required_privacy_acknowledgements", False
                    ):
                        await checkbox.check()
                    else:
                        return {
                            "status": "blocked",
                            "reason": (
                                "Account creation requires a privacy/terms "
                                "acknowledgement that is not authorized in config."
                            ),
                        }
            except Exception:
                pass

        labels = (
            ("Create Account", "Register", "Create account")
            if create_screen
            else ("Continue", "Sign In", "Sign in", "Log In", "Log in")
        )
        action = None
        for _ in range(6):
            action = await self._find_external_action(account_root, labels)
            if action is not None:
                break
            await asyncio.sleep(0.4)
        if action is None:
            return {
                "status": "blocked",
                "reason": (
                    "Credentials were filled securely, but no recognized "
                    "account action was visible."
                ),
            }

        try:
            await action.click()
        except Exception as exc:
            return {
                "status": "blocked",
                "reason": (
                    "The account action could not be completed: "
                    + self._safe_browser_error(exc)
                ),
            }
        try:
            await action.wait_for_element_state("hidden", timeout=8000)
        except Exception:
            pass
        await asyncio.sleep(0.5)
        print(
            f"  [Account] {'Submitted account form' if create_screen else 'Signed in/continued'} "
            f"for {provider}; credential values were not logged."
        )
        return {
            "status": "performed",
            "created": create_screen,
            "acknowledgement": acknowledgement_required,
        }

    async def _wait_for_external_interactive(self, page):
        """Wait through an ATS SPA loading screen before inspecting controls."""
        try:
            await page.wait_for_selector(
                (
                    "input:not([type='hidden']), button, [role='button'], "
                    "a[href]"
                ),
                state="visible",
                timeout=12000,
            )
        except Exception:
            pass

    async def _dismiss_external_cookie_banner(self, page):
        """Reject optional cookies without asking the vision model."""
        action = await self._find_external_action(
            page,
            (
                "Reject All",
                "Reject all",
                "Decline All",
                "Decline all",
                "Reject Optional Cookies",
                "Decline Optional Cookies",
            ),
        )
        if action is None:
            return False
        try:
            await action.click()
            await asyncio.sleep(0.8)
            print("  [ExtApply] Rejected optional cookies.")
            return True
        except Exception:
            return False

    async def _external_blocker(self, page):
        """Return a reason when automation must hand control to a person."""
        current_url = (page.url or "").lower()
        if "idmsa.apple.com/idmswebauth/signin" in current_url:
            return (
                "Apple Careers requires the candidate to sign in with an "
                "Apple Account in this browser profile."
            )
        selectors = (
            "iframe[src*='recaptcha']",
            "iframe[title*='reCAPTCHA']",
            "iframe[src*='hcaptcha']",
            "[class*='captcha']",
            "input[type='password']",
        )
        for selector in selectors:
            try:
                for candidate in await page.query_selector_all(selector):
                    if await candidate.is_visible():
                        if "password" in selector:
                            return "The ATS requires an account or sign-in."
                        return "The application contains a CAPTCHA."
            except Exception:
                pass
        try:
            body_text = ((await page.inner_text("body")) or "").lower()
            if (
                "verify you are human" in body_text
                or "security verification" in body_text
            ):
                return "The application requires human verification."
        except Exception:
            pass
        return ""

    async def _required_external_fields_missing(self, page):
        """List required controls that still have no value."""
        missing = []
        root = await self._external_form_root(page)
        if root is None:
            return missing
        controls = await root.query_selector_all(
            "input[required], input[aria-required='true'], "
            "select[required], select[aria-required='true'], "
            "textarea[required], textarea[aria-required='true']"
        )
        for control in controls:
            try:
                if await control.is_disabled():
                    continue
                control_type = (
                    await control.get_attribute("type") or ""
                ).strip().lower()
                if (
                    control_type not in {"file", "hidden"}
                    and not await control.is_visible()
                ):
                    continue
                if control_type == "hidden":
                    continue
                if control_type == "radio":
                    group_has_selection = await control.evaluate(
                        """
                        el => {
                          const root = el.form || document;
                          return Array.from(
                            root.querySelectorAll('input[type="radio"]')
                          ).some(item => item.name === el.name && item.checked);
                        }
                        """
                    )
                    empty = not group_has_selection
                elif control_type == "checkbox":
                    empty = not await control.is_checked()
                elif control_type == "file":
                    # input_value() is unreliable for custom upload widgets
                    # (e.g. SparkHire): check the actual attached file list, and
                    # fall back to any file input on the form having a file.
                    empty = await control.evaluate(
                        "el => !(el.files && el.files.length)"
                    )
                    if empty:
                        empty = not await root.evaluate(
                            "el => Array.from("
                            "el.querySelectorAll('input[type=file]'))"
                            ".some(i => i.files && i.files.length)"
                        )
                else:
                    empty = not (await control.input_value() or "").strip()
                if not empty:
                    continue
                question = await self._external_field_question(control)
                label = (
                    question
                    or await control.get_attribute("name")
                    or control_type
                    or "required field"
                )
                if label not in missing:
                    missing.append(str(label)[:120])
            except Exception:
                pass
        return missing

    async def _find_external_action(self, page, labels):
        """Find a visible ATS action by strict normalized button text.

        Searches the main frame AND every child frame — embedded ATS widgets
        (e.g. SparkHire) render their form and Submit button inside an iframe.
        """
        normalized_labels = {
            re.sub(r"\s+", " ", label.strip().lower()) for label in labels
        }
        contexts = [page]
        try:
            contexts.extend(
                frame for frame in page.frames if frame != page.main_frame
            )
        except Exception:
            pass
        candidates = []
        for context in contexts:
            try:
                candidates.extend(
                    await context.query_selector_all(
                        "[role='button'], button, input[type='submit'], a"
                    )
                )
            except Exception:
                pass
        for candidate in candidates:
            try:
                text = (
                    (await candidate.inner_text())
                    or (await candidate.get_attribute("value"))
                    or (await candidate.get_attribute("aria-label"))
                    or ""
                )
                normalized = re.sub(r"\s+", " ", text.strip().lower())
                normalized = normalized.rstrip(" ›»→")
                if normalized not in normalized_labels:
                    continue
                if await candidate.is_disabled():
                    continue

                # Some ATSes place the exact action below the visible part of
                # a scrollable modal. Scroll only exact matches, then ensure
                # the action is genuinely exposed before returning it.
                await candidate.scroll_into_view_if_needed(timeout=3000)
                if not await candidate.is_visible():
                    continue
                is_topmost = await candidate.evaluate(
                    """
                    el => {
                      const rect = el.getBoundingClientRect();
                      const x = Math.max(
                        0,
                        Math.min(window.innerWidth - 1, rect.left + rect.width / 2)
                      );
                      const y = Math.max(
                        0,
                        Math.min(window.innerHeight - 1, rect.top + rect.height / 2)
                      );
                      const top = document.elementFromPoint(x, y);
                      return !top || top === el || el.contains(top);
                    }
                    """
                )
                if is_topmost:
                    return candidate
            except Exception:
                pass
        return None

    async def _tag_visual_agent_elements(self, page):
        """Tag visible controls so the vision model can select one safely."""
        try:
            return await page.evaluate(
                """
                () => {
                  document.querySelectorAll('[data-apply-agent-id]').forEach(
                    el => el.removeAttribute('data-apply-agent-id')
                  );
                  const selector = [
                    'button',
                    'a',
                    'input:not([type="hidden"])',
                    'textarea',
                    'select',
                    '[role="button"]',
                    '[role="checkbox"]',
                    '[role="radio"]',
                    '[role="combobox"]'
                  ].join(',');
                  const clean = value =>
                    (value || '').replace(/\\s+/g, ' ').trim().slice(0, 180);
                  const output = [];
                  for (const el of document.querySelectorAll(selector)) {
                    const rect = el.getBoundingClientRect();
                    const style = window.getComputedStyle(el);
                    if (
                      rect.width < 2 || rect.height < 2 ||
                      rect.bottom < 0 || rect.top > window.innerHeight ||
                      rect.right < 0 || rect.left > window.innerWidth ||
                      style.display === 'none' || style.visibility === 'hidden'
                    ) continue;
                    const centerX = Math.max(
                      0,
                      Math.min(window.innerWidth - 1, rect.left + rect.width / 2)
                    );
                    const centerY = Math.max(
                      0,
                      Math.min(window.innerHeight - 1, rect.top + rect.height / 2)
                    );
                    const topElement = document.elementFromPoint(centerX, centerY);
                    if (
                      topElement &&
                      topElement !== el &&
                      !el.contains(topElement) &&
                      !topElement.contains(el)
                    ) continue;
                    const id = `agent-${output.length + 1}`;
                    el.setAttribute('data-apply-agent-id', id);
                    let label = clean(
                      el.getAttribute('aria-label') ||
                      el.innerText ||
                      el.value ||
                      el.getAttribute('placeholder') ||
                      el.getAttribute('name')
                    );
                    if (!label && el.labels && el.labels.length) {
                      label = clean(
                        Array.from(el.labels).map(x => x.innerText).join(' ')
                      );
                    }
                    output.push({
                      id,
                      tag: el.tagName.toLowerCase(),
                      type: clean(el.getAttribute('type')),
                      role: clean(el.getAttribute('role')),
                      label,
                      required:
                        el.required === true ||
                        el.getAttribute('aria-required') === 'true',
                      disabled:
                        el.disabled === true ||
                        el.getAttribute('aria-disabled') === 'true',
                      x: Math.round(rect.left),
                      y: Math.round(rect.top),
                      width: Math.round(rect.width),
                      height: Math.round(rect.height)
                    });
                    if (output.length >= 100) break;
                  }
                  return output;
                }
                """
            )
        except Exception as exc:
            print(f"  [Vision Agent] Could not inspect controls: {exc}")
            return []

    def _save_vision_step(self, screenshot: bytes, plan) -> str:
        """Write one screenshot per vision-agent decision, named by the action."""
        try:
            from pathlib import Path
            directory = Path(getattr(self, "_vision_step_dir", "output/vision_steps"))
            directory.mkdir(parents=True, exist_ok=True)
            self._vision_step_i = getattr(self, "_vision_step_i", 0) + 1
            job_id = getattr(self, "_vision_job_id", "job")
            if plan:
                tag = str(plan.get("action") or "action")
                detail = str(plan.get("element_id") or plan.get("question") or "")
            else:
                tag, detail = "no-action", ""
            stem = f"{safe_filename(job_id)}_{self._vision_step_i:02d}_{safe_filename(tag)}"
            if detail:
                stem += f"_{safe_filename(detail)}"
            path = directory / f"{stem[:120]}.png"
            path.write_bytes(screenshot)
            print(f"  [Vision Agent] Saved decision screenshot: {path}")
            return str(path)
        except Exception as exc:
            print(
                "  [Vision Agent] Could not save decision screenshot: "
                f"{type(exc).__name__}"
            )
            return ""

    async def _run_visual_agent_step(
        self,
        page,
        analyzer,
        mode,
        allow_generic_submit,
        provider,
    ):
        """Let the local vision/text models choose and execute one UI action."""
        if not analyzer or not getattr(analyzer, "vision_model", None):
            return {"status": "unavailable"}

        candidates = await self._tag_visual_agent_elements(page)
        if not candidates:
            return {"status": "unavailable"}
        try:
            screenshot = await page.screenshot()
            plan = await analyzer.plan_application_screen(
                screenshot,
                candidates,
            )
        except Exception as exc:
            self._save_vision_step(screenshot, None)
            return {"status": "blocked", "reason": str(exc)}
        # Save the exact frame the vision model saw for this decision.
        self._save_vision_step(screenshot, plan)
        if not plan:
            return {
                "status": "blocked",
                "reason": "The local vision model did not return a valid action.",
            }

        action = plan.get("action")
        if action == "scroll_down":
            await page.mouse.wheel(0, 650)
            await asyncio.sleep(0.8)
            return {"status": "performed"}
        if action == "scroll_up":
            await page.mouse.wheel(0, -650)
            await asyncio.sleep(0.8)
            return {"status": "performed"}
        if action == "wait":
            await asyncio.sleep(1.5)
            return {"status": "performed"}
        if action == "success":
            return {"status": "success"}
        if action == "blocked":
            return {
                "status": "blocked",
                "reason": plan.get("reason") or "The vision agent reported a blocker.",
            }

        element_id = str(plan.get("element_id") or "")
        candidate = next(
            (item for item in candidates if item.get("id") == element_id),
            None,
        )
        if not candidate:
            return {
                "status": "blocked",
                "reason": "The vision agent selected an element that is not visible.",
            }
        selector = f'[data-apply-agent-id="{element_id}"]'
        element = await page.query_selector(selector)
        if not element or not await element.is_visible():
            return {
                "status": "blocked",
                "reason": "The selected UI element disappeared before execution.",
            }

        label = str(candidate.get("label") or "").strip()
        print(
            f"  [Vision Agent] Executing {action} on "
            f"'{label[:100]}' ({element_id})"
        )
        normalized_label = re.sub(r"\s+", " ", label.lower())
        final_submit_labels = {
            "submit application",
            "send application",
            "complete application",
            "finish application",
        }
        if action == "click":
            if normalized_label in final_submit_labels:
                if mode != "automatic" or (
                    provider == "generic" and not allow_generic_submit
                ):
                    return {
                        "status": "ready_for_review",
                        "reason": (
                            "The vision agent reached the final submission "
                            "control and stopped as configured."
                        ),
                    }
            await element.click()
            await asyncio.sleep(1.5)
            return {"status": "performed"}

        if action == "fill":
            element_tag = str(candidate.get("tag") or "").lower()
            element_type = str(candidate.get("type") or "").lower()
            if element_tag not in {"input", "textarea"}:
                return {
                    "status": "blocked",
                    "reason": (
                        "The vision agent tried to fill a non-form element; "
                        "the action was rejected."
                    ),
                }
            if element_type in {"password", "file"}:
                return {
                    "status": "blocked",
                    "reason": f"The vision agent cannot fill a {element_type} field.",
                }
            question = (
                str(plan.get("question") or "").strip()
                or label
                or "Application form field"
            )
            answer = await analyzer.answer_form_question(question)
            if answer in (None, ""):
                return {
                    "status": "blocked",
                    "reason": f"No verified answer was produced for: {question}",
                }
            await element.fill(str(answer))
            await asyncio.sleep(0.4)
            return {"status": "performed"}

        return {"status": "unavailable"}

    async def _external_submission_confirmed(self, page):
        """Require a positive ATS confirmation after the final click."""
        phrases = (
            "application submitted",
            "application has been submitted",
            "thank you for applying",
            "thanks for applying",
            "we have received your application",
            "application received",
        )
        for _ in range(10):
            try:
                url = (page.url or "").lower()
                # Check the main frame AND every child frame — embedded ATS
                # widgets (e.g. SparkHire) show the confirmation inside an iframe.
                contexts = [page]
                try:
                    contexts.extend(
                        frame for frame in page.frames
                        if frame != page.main_frame
                    )
                except Exception:
                    pass
                for context in contexts:
                    try:
                        body_text = (
                            (await context.inner_text("body")) or ""
                        ).lower()
                    except Exception:
                        continue
                    if any(phrase in body_text for phrase in phrases):
                        return True
                if any(
                    marker in url
                    for marker in ("/confirmation", "/thank-you", "/submitted")
                ):
                    return True
            except Exception:
                pass
            await asyncio.sleep(1)
        return False

    async def _save_external_review_screenshot(
        self, page, job, provider, output_dir
    ):
        try:
            path = review_screenshot_path(
                output_dir,
                job.get("id") or job.get("title"),
                provider,
            )
            await page.screenshot(path=str(path), full_page=True)
            return str(path)
        except Exception as exc:
            print(f"  [ExtApply] Could not save review screenshot: {exc}")
            return ""

    async def _run_external_application(
        self,
        page,
        job,
        personal_info,
        apply_answers,
        skill_years,
        cv_path,
        analyzer,
        settings,
    ):
        """Fill a supported external ATS flow and optionally submit it."""
        settings = settings or {}
        mode = normalize_submit_mode(settings.get("submit_mode"))
        # Per-decision vision screenshots (one PNG each time the vision agent runs)
        self._vision_step_i = 0
        self._vision_step_dir = settings.get(
            "vision_step_dir", "output/vision_steps"
        )
        self._vision_job_id = str((job or {}).get("id") or "job")
        supported = {
            str(provider).strip().lower()
            for provider in settings.get(
                "supported_providers", DEFAULT_SUPPORTED_PROVIDERS
            )
        }
        allow_generic = bool(settings.get("allow_generic_forms", True))
        allow_generic_submit = bool(
            settings.get("allow_generic_automatic_submit", False)
        )
        max_steps = max(1, min(int(settings.get("max_steps", 8)), 15))
        review_dir = settings.get(
            "review_screenshot_dir", "output/application_reviews"
        )
        external_analyzer = (
            analyzer if settings.get("allow_model_answers", False) else None
        )
        vision_analyzer = (
            analyzer if settings.get("allow_vision_agent", False) else None
        )
        credential_store = None
        credentials_path = settings.get("account_credentials_path")
        if credentials_path:
            try:
                credential_store = AccountCredentialStore(credentials_path)
            except FileNotFoundError:
                print(
                    "  [Account] Runtime credential file is not present; "
                    "account screens will require manual action."
                )
            except Exception as exc:
                print(
                    "  [Account] Could not load runtime credentials: "
                    f"{type(exc).__name__}"
                )

        try:
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
        except Exception:
            pass
        await asyncio.sleep(1)
        try:
            await page.evaluate("window.scrollTo(0, 0)")
        except Exception:
            pass

        provider = detect_ats_provider(page.url)
        if provider == "generic" and not allow_generic:
            return ExternalApplyOutcome(
                "manual_required",
                provider,
                page.url,
                "The company application system is not enabled.",
            )
        if provider != "generic" and provider not in supported:
            return ExternalApplyOutcome(
                "manual_required",
                provider,
                page.url,
                f"The {provider} adapter is disabled in config.",
            )

        workday_apply_url = ""
        resumed_workday_application = False

        for _step in range(1, max_steps + 1):
            await self._wait_for_external_interactive(page)
            if await self._dismiss_external_cookie_banner(page):
                continue
            provider = detect_ats_provider(page.url)
            current_external_url = page.url or ""
            lowered_external_url = current_external_url.lower()
            if (
                provider == "workday"
                and "/apply/" in lowered_external_url
                and "/login" not in lowered_external_url
            ):
                workday_apply_url = current_external_url
            elif (
                provider == "workday"
                and workday_apply_url
                and not resumed_workday_application
                and "/login" not in lowered_external_url
            ):
                print(
                    "  [Account] Authentication completed; returning to the "
                    "saved Workday application."
                )
                resumed_workday_application = True
                await page.goto(
                    workday_apply_url,
                    wait_until="domcontentloaded",
                    timeout=20000,
                )
                continue

            account_result = await self._handle_account_screen(
                page,
                provider,
                credential_store,
                settings,
            )
            if account_result.get("status") == "performed":
                continue
            if account_result.get("status") == "blocked":
                screenshot = await self._save_external_review_screenshot(
                    page, job, provider, review_dir
                )
                return ExternalApplyOutcome(
                    "manual_required",
                    provider,
                    page.url,
                    account_result.get("reason", "Account action is required."),
                    screenshot_path=screenshot,
                )

            blocker = await self._external_blocker(page)
            if blocker:
                screenshot = await self._save_external_review_screenshot(
                    page, job, provider, review_dir
                )
                return ExternalApplyOutcome(
                    "manual_required",
                    provider,
                    page.url,
                    blocker,
                    screenshot_path=screenshot,
                )

            if (
                provider == "apple"
                and "/details/" in (page.url or "").lower()
            ):
                start = await self._find_external_action(
                    page,
                    (
                        "Submit Resume",
                        "Apply",
                        "Apply now",
                    ),
                )
                if start is not None:
                    await start.click()
                    await asyncio.sleep(1.5)
                    continue

            report = await self._fill_external_step(
                page,
                personal_info,
                apply_answers,
                skill_years,
                cv_path,
                external_analyzer,
            )
            await asyncio.sleep(0.5)
            missing = await self._required_external_fields_missing(page)

            # Some links land on the company job page before opening the form.
            # Let the local vision agent identify the site's own start action.
            if report["controls_seen"] == 0:
                visual = await self._run_visual_agent_step(
                    page,
                    vision_analyzer,
                    mode,
                    allow_generic_submit,
                    provider,
                )
                if visual.get("status") == "performed":
                    continue
                if visual.get("status") == "ready_for_review":
                    screenshot = await self._save_external_review_screenshot(
                        page, job, provider, review_dir
                    )
                    return ExternalApplyOutcome(
                        "ready_for_review",
                        provider,
                        page.url,
                        visual.get("reason", ""),
                        screenshot_path=screenshot,
                    )
                if visual.get("status") == "blocked":
                    screenshot = await self._save_external_review_screenshot(
                        page, job, provider, review_dir
                    )
                    return ExternalApplyOutcome(
                        "manual_required",
                        provider,
                        page.url,
                        visual.get("reason", "The visual agent stopped."),
                        screenshot_path=screenshot,
                    )

                # Deterministic fallback when no vision model is configured.
                start = await self._find_external_action(
                    page,
                    (
                        "Apply now",
                        "Apply for this job",
                        "Apply",
                        "Start application",
                        "Submit resume",
                    ),
                )
                if start:
                    await start.click()
                    await asyncio.sleep(1.5)
                    continue

            next_button = await self._find_external_action(
                page,
                (
                    "Next",
                    "Continue",
                    "Save and continue",
                    "Continue application",
                ),
            )
            submit_button = await self._find_external_action(
                page,
                (
                    "Submit application",
                    "Submit",
                    "Send application",
                    "Complete application",
                ),
            )

            if missing:
                visual = await self._run_visual_agent_step(
                    page,
                    vision_analyzer,
                    mode,
                    allow_generic_submit,
                    provider,
                )
                if visual.get("status") == "performed":
                    continue
                screenshot = await self._save_external_review_screenshot(
                    page, job, provider, review_dir
                )
                return ExternalApplyOutcome(
                    "manual_required",
                    provider,
                    page.url,
                    "Required fields could not be answered safely.",
                    missing_fields=missing,
                    screenshot_path=screenshot,
                )

            if next_button:
                await next_button.click()
                await asyncio.sleep(1.5)
                continue

            if submit_button:
                if mode != "automatic" or (
                    provider == "generic" and not allow_generic_submit
                ):
                    screenshot = await self._save_external_review_screenshot(
                        page, job, provider, review_dir
                    )
                    return ExternalApplyOutcome(
                        "ready_for_review",
                        provider,
                        page.url,
                        "The form is filled and stopped before final submission.",
                        screenshot_path=screenshot,
                    )

                await submit_button.click()
                if await self._external_submission_confirmed(page):
                    return ExternalApplyOutcome(
                        "submitted",
                        provider,
                        page.url,
                        "The ATS displayed a submission confirmation.",
                    )
                screenshot = await self._save_external_review_screenshot(
                    page, job, provider, review_dir
                )
                return ExternalApplyOutcome(
                    "manual_required",
                    provider,
                    page.url,
                    "The submit control was clicked, but receipt was not confirmed.",
                    screenshot_path=screenshot,
                )

            visual = await self._run_visual_agent_step(
                page,
                vision_analyzer,
                mode,
                allow_generic_submit,
                provider,
            )
            if visual.get("status") == "performed":
                continue
            if visual.get("status") == "ready_for_review":
                screenshot = await self._save_external_review_screenshot(
                    page, job, provider, review_dir
                )
                return ExternalApplyOutcome(
                    "ready_for_review",
                    provider,
                    page.url,
                    visual.get("reason", ""),
                    screenshot_path=screenshot,
                )
            if visual.get("status") == "success":
                if await self._external_submission_confirmed(page):
                    return ExternalApplyOutcome(
                        "submitted",
                        provider,
                        page.url,
                        "The ATS displayed a submission confirmation.",
                    )
            if visual.get("status") == "blocked":
                screenshot = await self._save_external_review_screenshot(
                    page, job, provider, review_dir
                )
                return ExternalApplyOutcome(
                    "manual_required",
                    provider,
                    page.url,
                    visual.get("reason", "The visual agent stopped."),
                    screenshot_path=screenshot,
                )

            screenshot = await self._save_external_review_screenshot(
                page, job, provider, review_dir
            )
            return ExternalApplyOutcome(
                "manual_required",
                provider,
                page.url,
                "No recognized next or final-submit control was found.",
                screenshot_path=screenshot,
            )

        screenshot = await self._save_external_review_screenshot(
            page, job, provider, review_dir
        )
        return ExternalApplyOutcome(
            "manual_required",
            provider,
            page.url,
            f"The application exceeded the configured {max_steps}-step limit.",
            screenshot_path=screenshot,
        )

    async def auto_apply_to_jobs(
        self,
        jobs,
        max_per_run=2,
        easy_apply_only=False,
        analyzer=None,
        apply_answers=None,
        skill_years=None,
        personal_info=None,
        cv_path=None,
        external_apply=None,
        final_submit_enabled=True,
    ):
        applied = 0
        attempted = 0
        skipped = 0
        applied_job_ids = []
        manual_apply_links = []
        review_ready = []
        external_results = []
        external_settings = external_apply or {}
        external_enabled = bool(external_settings.get("enabled", False))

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
                        "manual_apply": manual_apply_links,
                        "review_ready": review_ready,
                        "external_results": external_results,
                    }

            max_allowed = max_per_run if max_per_run and max_per_run > 0 else len(jobs)

            for job in jobs:
                if attempted >= max_allowed:
                    break

                attempted += 1
                title = job.get('title', 'Unknown')
                job_cv_path = job.get("tailored_cv_path") or cv_path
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

                    if not is_easy and not external_enabled:
                        queued_job = dict(job)
                        queued_job["external_apply"] = {
                            "status": "manual_required",
                            "provider": "unknown",
                            "apply_url": job.get("link", ""),
                            "reason": "External applications are disabled in config.",
                            "missing_fields": [],
                            "screenshot_path": "",
                        }
                        manual_apply_links.append(queued_job)
                        skipped += 1
                        continue

                    pages_before_click = {
                        candidate: candidate.url for candidate in context.pages
                    }
                    opened_external_page = None
                    if not is_easy:
                        try:
                            async with context.expect_page(
                                timeout=12000
                            ) as page_info:
                                await apply_btn.click()
                            opened_external_page = await page_info.value
                        except Exception:
                            # The site may navigate the same tab or reuse a
                            # previously opened named tab instead of creating one.
                            pass
                    else:
                        await apply_btn.click()
                    await asyncio.sleep(2)

                    did_submit = False

                    if not is_easy:
                        print(f"  [AutoApply] External apply for: {title}")
                        ext_page = opened_external_page
                        try:
                            for _ in range(10):
                                changed_pages = [
                                    candidate
                                    for candidate in context.pages
                                    if candidate != page
                                    and (
                                        candidate not in pages_before_click
                                        or candidate.url
                                        != pages_before_click.get(candidate)
                                    )
                                ]
                                if changed_pages:
                                    ext_page = changed_pages[-1]
                                    break
                                if "linkedin.com" not in (page.url or "").lower():
                                    ext_page = page
                                    break
                                await asyncio.sleep(0.5)
                            if ext_page is None:
                                ext_page = page

                            if "linkedin.com" in (ext_page.url or "").lower():
                                raise RuntimeError(
                                    "LinkedIn recorded the Apply click but the "
                                    "external application page did not open "
                                    "inside the automated browser."
                                )

                            outcome = await self._run_external_application(
                                ext_page,
                                job,
                                personal_info,
                                apply_answers,
                                skill_years,
                                job_cv_path,
                                analyzer,
                                external_settings,
                            )
                            outcome_data = outcome.as_dict()
                            external_results.append(
                                {
                                    "job_id": job.get("id"),
                                    "title": title,
                                    "company": job.get("company"),
                                    **outcome_data,
                                }
                            )
                            result_job = dict(job)
                            result_job["external_apply"] = outcome_data

                            if outcome.status == "submitted":
                                applied += 1
                                applied_job_ids.append(job.get("id"))
                                did_submit = True
                                print(
                                    f"  [AutoApply] External submitted via "
                                    f"{outcome.provider}: {title}"
                                )
                            elif outcome.status == "ready_for_review":
                                review_ready.append(result_job)
                                print(
                                    f"  [AutoApply] External form ready for review "
                                    f"via {outcome.provider}: {title}"
                                )
                            else:
                                manual_apply_links.append(result_job)
                                print(
                                    f"  [AutoApply] Manual action required via "
                                    f"{outcome.provider}: {outcome.reason}"
                                )
                        except Exception as e:
                            safe_error = self._safe_browser_error(e)
                            print(
                                f"  [AutoApply] External apply error: {safe_error}"
                            )
                            failed_job = dict(job)
                            failed_job["external_apply"] = {
                                "status": "manual_required",
                                "provider": (
                                    detect_ats_provider(ext_page.url)
                                    if ext_page
                                    else "unknown"
                                ),
                                "apply_url": (
                                    ext_page.url
                                    if ext_page
                                    else job.get("link", "")
                                ),
                                "reason": safe_error,
                                "missing_fields": [],
                                "screenshot_path": "",
                            }
                            manual_apply_links.append(failed_job)
                        finally:
                            if ext_page is not None and ext_page != page:
                                try:
                                    await ext_page.close()
                                except Exception:
                                    pass

                        if not did_submit:
                            skipped += 1
                        await self._dismiss_apply_modal(page)
                        continue

                    if is_easy:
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
                            # LinkedIn file inputs are often hidden. Playwright can
                            # still set them, ensuring this job's tailored PDF is
                            # used instead of whichever resume was selected before.
                            await self._try_upload_resume(page, job_cv_path, "AutoApply")
                            await self._try_fill_easy_apply_form(page, analyzer, apply_answers, skill_years, personal_info)
                            await asyncio.sleep(1)

                            # Check buttons in priority order — re-query fresh each step
                            submit_btn = await self._find_step_button(page, ["Submit application", "Submit"])
                            if submit_btn:
                                if not final_submit_enabled:
                                    screenshot = await self._save_external_review_screenshot(
                                        page,
                                        job,
                                        "linkedin-easy-apply",
                                        external_settings.get(
                                            "review_screenshot_dir",
                                            "output/application_reviews",
                                        ),
                                    )
                                    review_job = dict(job)
                                    review_job["external_apply"] = {
                                        "status": "ready_for_review",
                                        "provider": "linkedin-easy-apply",
                                        "apply_url": page.url,
                                        "reason": (
                                            "The Easy Apply form is complete and "
                                            "the E2E test stopped before submission."
                                        ),
                                        "missing_fields": [],
                                        "screenshot_path": screenshot,
                                    }
                                    review_ready.append(review_job)
                                    print(
                                        "  [AutoApply] Easy Apply ready for review; "
                                        "final submission disabled for this run."
                                    )
                                    break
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
            "review_ready": review_ready,
            "external_results": external_results,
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
