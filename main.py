import asyncio
import json
import yaml
import schedule
import time
from datetime import datetime
from scraper import LinkedInScraper
from database import JobDatabase
from telegram_bot import TelegramNotifier
from analyzer import JobAnalyzer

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

async def run_bot():
    config = load_config()
    secrets = load_secrets()
    if not secrets:
        return

    db = JobDatabase()
    scraper = LinkedInScraper(secrets.get("LINKEDIN_EMAIL"), secrets.get("LINKEDIN_PASSWORD"))
    notifier = TelegramNotifier(secrets["TELEGRAM_BOT_TOKEN"], secrets["TELEGRAM_CHAT_ID"])
    
    analyzer = None
    if config.get("llm_settings", {}).get("enabled"):
        analyzer = JobAnalyzer(
            model_name=config["llm_settings"]["model_name"],
            cv_path=config["cv_path"]
        )

    print(f"[{datetime.now()}] Starting job search...")
    
    search_criteria = config["search_criteria"]
    jobs = await scraper.search_jobs(search_criteria["keywords"], search_criteria["location"])
    
    print(f"Total jobs collected from scraper: {len(jobs)}")
    
    new_jobs_found = 0
    for job in jobs:
        is_new = db.is_job_new(job["id"])
        if is_new:
            print(f"--- Processing New Job: {job['title']} at {job['company']} ---")
            
            # Analyze fit if LLM is enabled
            is_good_fit = True
            reasoning = "LLM analysis disabled."
            
            if analyzer:
                if job.get("description") and len(job["description"]) > 100:
                    print(f"  > Requesting AI Analysis for: {job['title']}...")
                    is_good_fit, reasoning, missing, suggestions = await analyzer.analyze_fit(job["title"], job["description"])
                    print(f"  > AI Fit Result: {'PASS' if is_good_fit else 'FAIL'}")
                    print(f"  > AI Reasoning: {reasoning}")
                    
                    # Store extra analysis in the job object to pass to notifier
                    job["analysis"] = {
                        "reasoning": reasoning,
                        "missing": missing,
                        "suggestions": suggestions
                    }
                else:
                    print(f"  > Skipping AI Analysis: No detailed description found for this job.")
                    is_good_fit = False 
                    reasoning = "Could not find job description to analyze."
            
            if is_good_fit:
                print(f"  > Action: Sending Telegram notification...")
                # Get potential contacts
                contacts = await scraper.get_company_contacts(job["company"])
                
                # Send to Telegram
                analysis_data = job.get("analysis") if analyzer else None
                await notifier.send_job_notification(job, contacts, analysis_data)
                
                # Add to DB
                db.add_job(job["id"], job["title"], job["company"], job["link"])
                new_jobs_found += 1
            else:
                print(f"  > Action: Skipping (not a good fit).")
                # We still add it to DB so we don't re-analyze it every time
                db.add_job(job["id"], job["title"], job["company"], job["link"])
        else:
            print(f"Skipping Job: {job['title']} (Already in database)")
            
        # Sleep a bit to avoid hitting telegram rate limits
        await asyncio.sleep(1)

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

