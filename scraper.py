import asyncio
from playwright.async_api import async_playwright
import urllib.parse

class LinkedInScraper:
    def __init__(self, email, password):
        self.email = email
        self.password = password

    async def login(self, page):
        print("Logging into LinkedIn...")
        await page.goto("https://www.linkedin.com/login")
        await page.fill("#username", self.email)
        await page.fill("#password", self.password)
        await page.click('button[type="submit"]')
        
        # Wait for the home page to load by looking for the profile photo or navigation
        try:
            await page.wait_for_selector(".global-nav__me", timeout=60000)
            print("Login successful!")
        except Exception:
            print("Login timed out or verification required. Check the browser window.")

    async def search_jobs(self, keywords, location):
        async with async_playwright() as p:
            # Set headless=False so you can see the login and solve any CAPTCHAs/Verification
            browser = await p.chromium.launch(headless=False)
            context = await browser.new_context()
            page = await context.new_page()
            
            # Login if needed (optional for public search, but better for details)
            if self.email and self.password:
                await self.login(page)

            # Construct search URL
            query = urllib.parse.quote(keywords)
            loc = urllib.parse.quote(location)
            url = f"https://www.linkedin.com/jobs/search/?keywords={query}&location={loc}&f_TPR=r86400" # past 24h
            
            await page.goto(url)
            
            # Wait for any of the common job list containers to appear
            try:
                await page.wait_for_selector(".jobs-search-results-list, .scaffold-layout__list-container, [data-test-results-container]", timeout=30000)
            except Exception:
                print("Results container not found, trying to proceed anyway...")

            # Wait for a bit more for content to render
            await asyncio.sleep(5)
            
            # Scroll down and up to trigger all lazy-loaded elements
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight/2)")
            await asyncio.sleep(2)
            await page.evaluate("window.scrollTo(0, 0)")
            await asyncio.sleep(2)

            # Extract jobs
            jobs = []
            # Try even more specific and broad selectors for job cards
            job_cards = await page.query_selector_all("li.jobs-search-results__list-item, div.job-card-container, .base-card, .base-search-card")
            
            print(f"Found {len(job_cards)} potential job cards on page.")

            for i, card in enumerate(job_cards[:10]):
                try:
                    # Let's see what's inside the card if we can't find the title
                    title_elem = await card.query_selector(".job-card-list__title, .base-search-card__title, .job-card-container__link, h3, h4")
                    company_elem = await card.query_selector(".job-card-container__company-name, .base-search-card__subtitle, .artdeco-entity-lockup__subtitle")
                    link_elem = await card.query_selector("a")
                    
                    if not title_elem:
                        # Fallback: try to find any link that looks like a title
                        title_elem = await card.query_selector("a[href*='/jobs/view/']")
                    
                    if not title_elem:
                        print(f"  [Card {i}] Missing title element. Inner text: {(await card.inner_text())[:50]}...")
                        continue

                    title = (await title_elem.inner_text()).strip()
                    # If title is just "New" or empty, try to get it from the link's aria-label or something
                    if not title or title.lower() == "new":
                        title = await title_elem.get_attribute("aria-label") or title

                    company = (await company_elem.inner_text()).strip() if company_elem else "Unknown"
                    link = await link_elem.get_attribute("href") if link_elem else None
                    
                    # If we don't have a link yet, try to get it from the title element itself
                    if not link and title_elem:
                        link = await title_elem.get_attribute("href")

                    if not link:
                        print(f"  [Card {i}] Missing link.")
                        continue
                        
                    if "linkedin.com/jobs/view/" not in link and not link.startswith("/"):
                        print(f"  [Card {i}] Link does not look like a job link: {link[:50]}...")
                        continue

                    full_link = f"https://www.linkedin.com{link}" if link.startswith("/") else link
                    full_link = full_link.split("?")[0]
                    
                    job_id = full_link.split("/view/")[-1].strip("/")
                    
                    print(f"  [Card {i}] Parsed: {title} at {company} (ID: {job_id})")
                    
                    jobs.append({
                        "id": job_id,
                        "title": title,
                        "company": company.split("\n")[0],
                        "link": full_link
                    })
                except Exception as e:
                    print(f"  [Card {i}] Error parsing: {e}")

            # Fetch descriptions for the jobs found
            for job in jobs:
                try:
                    print(f"  [Scraper] Fetching description for: {job['title']}...")
                    
                    # Instead of just navigating, let's try to click the job card first 
                    # as that is more reliable on LinkedIn's search page
                    job_link_selector = f"a[href*='{job['id']}']"
                    try:
                        await page.click(job_link_selector, timeout=5000)
                        await asyncio.sleep(2) # Wait for panel to open
                    except:
                        # Fallback to direct navigation if clicking fails
                        await page.goto(job["link"])
                    
                    # Try to find any of the description containers
                    # LinkedIn often uses 'jobs-description-content__text' or 'show-more-less-html__markup'
                    selectors = [
                        ".jobs-description__content",
                        ".show-more-less-html__markup",
                        ".jobs-box__html-content",
                        "#job-details",
                        ".jobs-description-content__text",
                        ".description__text"
                    ]
                    
                    description = ""
                    # We will try a few times to wait for the content (retries)
                    for attempt in range(3):
                        print(f"    [Attempt {attempt+1}/3] Checking for description selectors...")
                        for selector in selectors:
                            try:
                                element = await page.query_selector(selector)
                                if element:
                                    text = await element.inner_text()
                                    if len(text.strip()) > 100:
                                        description = text
                                        print(f"      [Found!] Selector '{selector}' worked. Content starts with: {description[:50]}...")
                                        break
                                    else:
                                        print(f"      [Too Short] Selector '{selector}' found text, but it's only {len(text.strip())} chars.")
                            except Exception as selector_err:
                                # Only log errors that aren't just 'not found'
                                pass
                        
                        if description: break
                        
                        print(f"    [Not Found] Retrying in 3 seconds. Scrolling to trigger render...")
                        await asyncio.sleep(3)
                        # Try scrolling the description panel if it exists
                        try: 
                            # Try to scroll the specific panel if it exists, otherwise scroll the whole page
                            panel = await page.query_selector(".jobs-search__job-details--container, .jobs-description")
                            if panel:
                                await panel.evaluate("el => el.scrollTop += 500")
                            else:
                                await page.mouse.wheel(0, 500)
                        except: pass
                            
                    if description:
                        job["description"] = description.strip()
                        print(f"  [Scraper] Success! Total chars: {len(description)}")
                        # Log if we see the key sections you mentioned
                        for keyword in ["About the Role", "Responsibilities", "Requirements"]:
                            if keyword.lower() in description.lower():
                                print(f"    [Check] Found section: '{keyword}'")
                    else:
                        # Log the entire HTML structure of the body to see what's actually there
                        body_classes = await page.evaluate("document.body.className")
                        print(f"  [Scraper] CRITICAL FAILURE. Body classes: {body_classes}")
                        
                        # Last ditch effort: get all text from the page and look for keywords
                        page_text = await page.inner_text("body")
                        if "About the job" in page_text or "Responsibilities" in page_text:
                            job["description"] = page_text
                            print("  [Scraper] Used 'Whole Page' fallback. Found keywords in global text.")
                        else:
                            print("  [Scraper] Could not find 'About the job' or 'Responsibilities' even in global text.")
                            job["description"] = ""
                        
                except Exception as e:
                    print(f"  [Scraper] Error fetching description for {job['title']}: {e}")
                    job["description"] = ""

            await browser.close()
            return jobs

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

