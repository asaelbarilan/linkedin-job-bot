# LinkedIn Job Bot 🤖

A fully automated LinkedIn job hunting bot. It searches LinkedIn (and optionally Indeed) daily, filters results by title and location, sends new jobs to Telegram, and auto-applies to Easy Apply listings using a local LLM to answer form questions.

## Features

- **Automated daily search** — runs at a scheduled time, scrapes LinkedIn job search or your personalised recommendations feed
- **Smart filtering** — include/exclude keywords for job titles and locations; blocks irrelevant geographies
- **Telegram notifications** — sends new job listings with company, location, and direct link
- **Auto-apply (Easy Apply)** — fills multi-step LinkedIn Easy Apply forms automatically:
  - Answers yes/no, years-of-experience, city, URL fields from config
  - Routes open-ended questions to a larger LLM for thoughtful answers
  - Falls back to `personal_info` for name, LinkedIn URL, GitHub, phone, email
  - Unknown number fields default to `1` to avoid form validation failures
- **Manual apply queue** — jobs without Easy Apply are sent to Telegram as a "Manual Apply Required" list
- **AI fit analysis** *(optional)* — scores each job against your CV, distinguishes hard gaps from fixable ones, and suggests CV tweaks
- **Indeed scraper** *(optional)* — scrapes Israeli Indeed in parallel
- **Persistent tracking** — SQLite database prevents duplicate notifications across runs

## Setup

### 1. Install dependencies

```cmd
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
```

### 2. Configure secrets

Copy `secrets.example.json` → `secrets.json` and fill in:

```json
{
  "TELEGRAM_BOT_TOKEN": "...",   // from @BotFather
  "TELEGRAM_CHAT_ID": "...",     // from @userinfobot
  "LINKEDIN_EMAIL": "...",
  "LINKEDIN_PASSWORD": "..."
}
```

### 3. Configure the bot

Copy `config.example.yaml` → `config.yaml` and edit:

| Section | What to set |
|---|---|
| `search_criteria` | keywords, location, max jobs, time filter |
| `role_filters` | title keywords to include / exclude |
| `location_filters` | allowed / blocked location strings |
| `personal_info` | your name, LinkedIn URL, GitHub, phone |
| `apply_answers` | canned answers for common form questions |
| `skill_years` | years of experience per skill |
| `llm_settings` | which Ollama models to use |
| `auto_apply` | enable auto-apply and set a per-run cap |

### 4. Set up Ollama (local LLM)

Install [Ollama](https://ollama.com/), then pull the models you want:

```bash
ollama pull qwen2.5:3b       # fast model — simple form questions (yes/no, years)
ollama pull llama3            # large model — open-ended form questions & fit analysis
```

Set the model names in `config.yaml` under `llm_settings`.  
LLM features are **optional** — set `llm_settings.enabled: false` and leave `form_fill_model` blank to skip them entirely.

### 5. Run

```cmd
python main.py
```

The bot runs once immediately on start, then again every day at `check_time` (default `10:00`).

## How it works

```
LinkedIn search / recommendations feed
        ↓
Title + location filters
        ↓
DB dedup (skip already-seen jobs)
        ↓
Telegram notification
        ↓
Auto-apply (Easy Apply) ──► form filled by config + LLM
        ↓
Manual apply queue sent to Telegram (non-Easy-Apply jobs)
```

## Project structure

```
main.py              # Orchestrator: search → filter → notify → apply
scraper.py           # LinkedIn Playwright scraper + Easy Apply bot
scraper_indeed.py    # Indeed Playwright scraper
analyzer.py          # Ollama LLM wrapper (fit analysis + form answering)
database.py          # SQLite job tracking
telegram_bot.py      # Telegram notification sender
config.example.yaml  # Config template (copy to config.yaml)
secrets.example.json # Secrets template (copy to secrets.json)
```

## Configuration reference

See `config.example.yaml` for a fully annotated example with all available options.

