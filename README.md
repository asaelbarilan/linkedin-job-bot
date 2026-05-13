# LinkedIn Job Search Bot

This bot searches for LinkedIn jobs daily and notifies you via Telegram.

## Features
- **Daily Automated Search**: Runs every day at your preferred time.
- **AI Career Coach**: Distinguishes between Hard Requirements (Degrees, etc.) and Fixable Skills (Libraries like LangChain).
- **CV Tweak Guide**: Gives you specific instructions on how to modify your CV for each job.
- **Smart Filtering**: Notifies you for perfect matches (✅) and fixable matches (🛠️).
- **Recruiter Discovery**: Generates direct links to find HR/recruiters at each company.
- **Persistent Tracking**: Remembers jobs you've already seen using a local database.

## Setup

1. **Environment Setup**:
   ```cmd
   python -m venv venv
   venv\Scripts\activate
   pip install -r requirements.txt
   playwright install chromium
   ```

2. **Ollama Setup (Local AI)**:
   - Install [Ollama](https://ollama.com/).
   - Pull your preferred model: `ollama pull gpt-oss:20b` (or `llama3`).

3. **Configuration**:
   - Copy `secrets.example.json` to `secrets.json` and fill in your:
     - `TELEGRAM_BOT_TOKEN`: From @BotFather.
     - `TELEGRAM_CHAT_ID`: From @userinfobot.
     - `LINKEDIN_EMAIL` / `LINKEDIN_PASSWORD`: Your credentials.
   - Copy `config.example.yaml` to `config.yaml` and set your keywords and `cv_path`.

4. **Run**:
   ```cmd
   python main.py
   ```

## How it Works
- The bot uses Playwright to scrape LinkedIn jobs based on your criteria.
- It filters for jobs posted in the last 24 hours.
- It stores found jobs in a local SQLite database (`jobs.db`) to ensure you only get notified once.
- Every morning at 10 AM, it sends a summary of new jobs and direct search links for company recruiters to your Telegram.



