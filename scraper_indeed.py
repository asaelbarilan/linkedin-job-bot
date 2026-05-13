import asyncio
import hashlib
import os
import urllib.parse

from playwright.async_api import async_playwright

BROWSER_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser_data_indeed")

JOBS_PER_PAGE = 15  # Indeed typically returns ~15 per page


class IndeedScraper:
    async def _launch_context(self, p):
        os.makedirs(BROWSER_DATA_DIR, exist_ok=True)
        return await p.chromium.launch_persistent_context(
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

    async def search_jobs(
        self,
        keywords,
        location="Tel Aviv",
        max_jobs=50,
        posted_at="past_24h",
        **kwargs,
    ):
        # fromage = days back: 1 = past 24h, 3 = past 3 days, 7 = past week
        fromage = "1" if posted_at == "past_24h" else "7"

        base_params = {
            "q": keywords,
            "l": location,
            "fromage": fromage,
            "sort": "date",
            "lang": "en",
        }
        base_url = f"https://il.indeed.com/jobs?{urllib.parse.urlencode(base_params)}"

        jobs = []
        seen_ids: set[str] = set()

        async with async_playwright() as p:
            context = await self._launch_context(p)
            page = await context.new_page()

            page_index = 1
            start = 0
            while len(jobs) < max_jobs:
                url = base_url + f"&start={start}"
                print(f"  [Indeed] Loading page {page_index} (start={start})")

                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=30000)

                    # Wait for job cards to appear (handles JS-rendered content)
                    try:
                        await page.wait_for_selector(
                            ".job_seen_beacon, td.resultContent, div[data-testid='slider_item']",
                            timeout=12000,
                        )
                    except Exception:
                        pass  # may already be loaded or page is empty
                    await asyncio.sleep(1)

                    # Detect CAPTCHA / block
                    page_text = (await page.inner_text("body")).lower()
                    if "captcha" in page_text or "unusual traffic" in page_text:
                        print("  [Indeed] Bot detection triggered. Stopping.")
                        break

                    # Find job cards
                    CARD_SEL = (
                        ".job_seen_beacon, "
                        "div[data-testid='slider_item'], "
                        "td.resultContent"
                    )
                    job_cards = await page.query_selector_all(CARD_SEL)
                    # Deduplicate by element handle (multiple selectors may match same element)
                    seen_handles = set()
                    unique_cards = []
                    for c in job_cards:
                        h = await c.evaluate("el => el.outerHTML.slice(0, 60)")
                        if h not in seen_handles:
                            seen_handles.add(h)
                            unique_cards.append(c)
                    job_cards = unique_cards
                    print(f"  [Indeed] Page {page_index}: {len(job_cards)} cards found.")

                    if not job_cards:
                        print("  [Indeed] No cards — end of results.")
                        break

                    found_new = 0
                    for card in job_cards:
                        if len(jobs) >= max_jobs:
                            break
                        try:
                            title_elem = await card.query_selector(
                                "h2.jobTitle a, "
                                "[data-testid='jobTitle'] a, "
                                "a[id^='job_']"
                            )
                            company_elem = await card.query_selector(
                                "[data-testid='company-name'], "
                                ".companyName, "
                                "span.css-1h7lukg"
                            )
                            location_elem = await card.query_selector(
                                "[data-testid='text-location'], "
                                ".companyLocation"
                            )

                            if not title_elem:
                                continue

                            title = (await title_elem.inner_text()).strip()
                            company = (await company_elem.inner_text()).strip() if company_elem else "Unknown"
                            location_text = (await location_elem.inner_text()).strip() if location_elem else ""

                            # Extract jk: prefer anchor id="job_XXXX", then data-jk on card/parent, then href param
                            anchor_id = (await title_elem.get_attribute("id") or "").strip()
                            raw_jk = ""
                            if anchor_id.startswith("job_"):
                                raw_jk = anchor_id[4:]  # strip "job_" prefix
                            if not raw_jk:
                                raw_jk = (
                                    await card.get_attribute("data-jk") or
                                    await card.get_attribute("data-job-id") or ""
                                ).strip()

                            href = (await title_elem.get_attribute("href") or "").strip()
                            if href.startswith("/"):
                                href = "https://il.indeed.com" + href

                            # Build a stable job ID
                            if raw_jk:
                                job_id = "indeed_" + raw_jk
                                if not href:
                                    href = f"https://il.indeed.com/viewjob?jk={raw_jk}"
                            elif "jk=" in href:
                                job_id = "indeed_" + href.split("jk=")[1].split("&")[0]
                                raw_jk = job_id.replace("indeed_", "")
                            else:
                                job_id = "indeed_" + hashlib.md5(
                                    f"{title}{company}".encode()
                                ).hexdigest()[:12]

                            # Always build clean link from jk if available
                            if raw_jk and not href:
                                href = f"https://il.indeed.com/viewjob?jk={raw_jk}"

                            if job_id in seen_ids:
                                continue
                            seen_ids.add(job_id)

                            safe_title = title.encode("ascii", "replace").decode("ascii")
                            safe_co = company.encode("ascii", "replace").decode("ascii")
                            print(f"    [Indeed p{page_index}] {safe_title} @ {safe_co}")

                            jobs.append(
                                {
                                    "id": job_id,
                                    "title": title,
                                    "company": company,
                                    "location": location_text,
                                    "link": href,
                                    "source": "indeed",
                                    "easy_apply": False,  # Indeed Apply handled separately
                                }
                            )
                            found_new += 1
                        except Exception as e:
                            print(f"    [Indeed] Card error: {e}")

                    if found_new == 0:
                        print("  [Indeed] All results seen or page empty. Stopping.")
                        break

                    start += JOBS_PER_PAGE
                    page_index += 1

                except Exception as e:
                    print(f"  [Indeed] Page {page_index} error: {e}")
                    break

            await context.close()

        print(f"[Indeed] Total jobs collected: {len(jobs)}")
        return jobs
