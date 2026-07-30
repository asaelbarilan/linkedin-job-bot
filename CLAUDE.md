# CLAUDE.md

Guidance for Claude Code (and humans) working in this repo.

## What this is

A personal LinkedIn (+ optional Indeed) job-hunting bot. Each run it:
1. Scrapes LinkedIn job search results **or** the personalised recommendations feed (Playwright, real Chromium, persistent login).
2. Filters jobs by title keywords and location.
3. De-duplicates against a local SQLite DB so the same job is never processed twice.
4. (Optional) Scores each job against the user's CV with a local Ollama LLM, splitting gaps into *hard* (degree/visa/years) vs *fixable* (libraries/tools).
5. Sends matches to Telegram.
6. (Optional) Auto-applies to LinkedIn **Easy Apply** jobs, filling forms from config + LLM; queues everything else as "manual apply".

Runs once on start, then daily at `check_time` via the `schedule` library.

## Run / dev commands

```cmd
venv\Scripts\activate
python main.py            # run the bot (runs once now, then daily)
run.bat                   # same, via batch wrapper
python test_apply.py      # standalone Easy-Apply test harness
python test_telegram.py   # verify Telegram credentials/chat
playwright install chromium   # one-time, after pip install
```

There is no test framework / linter configured. `test_*.py` are manual scripts, not pytest suites.

## Architecture

| File | Role |
|---|---|
| `main.py` | Orchestrator. Loads config/secrets, runs scrape → filter → notify → apply, schedules daily runs. Holds the title/location filter logic and `DEFAULT_*` keyword fallbacks. |
| `scraper.py` | `LinkedInScraper`: Playwright login (persistent cookies), search + recommendations scraping, description fetch, and the Easy-Apply / external-ATS form-filling engine (`auto_apply_to_jobs`). The largest and most fragile file. |
| `scraper_indeed.py` | `IndeedScraper`: il.indeed.com scraping. Returns jobs with `source: "indeed"`; these are always queued for **manual** apply. |
| `analyzer.py` | `JobAnalyzer`: Ollama wrapper. `analyze_fit()` for CV-vs-job scoring; `answer_form_question()` for filling forms (routes open-ended Qs to a larger model); `analyze_screenshot()` vision fallback. |
| `database.py` | `JobDatabase`: SQLite (`jobs.db`). Tracks seen jobs + applied flag. |
| `telegram_bot.py` | `TelegramNotifier`: sends HTML messages to a chat. |
| `config.yaml` | All behaviour knobs (gitignored). `config.example.yaml` is the tracked template. |
| `secrets.json` | LinkedIn + Telegram credentials (gitignored). `secrets.example.json` is the template. |

### Data flow contract

A "job" is a plain dict passed between modules. Keys: `id`, `title`, `company`, `link`, `location`, `source` (`"linkedin"`/`"indeed"`), `easy_apply` (bool), and optionally `description`, `analysis`. `id` is the LinkedIn job id or `indeed_<jk>`; it's the SQLite primary key.

### Config resolution

- Title filters: `role_filters.include/exclude_title_keywords`, falling back to `DEFAULT_INCLUDE/EXCLUDE_TITLE_KEYWORDS` in `main.py` if absent.
- Location filters: `location_filters.allowed/blocked_keywords`, fallback `DEFAULT_BLOCKED_LOCATION_KEYWORDS`. Remote/worldwide/EMEA/global always pass.
- Form answers are resolved in priority order: `skill_years` (for "years of X") → `apply_answers` (substring match on question) → `personal_info` fields → LLM (`answer_form_question`) → hardcoded fallbacks (work-auth → yes, PhD → no, sponsorship → no, unknown numeric → "1").

## Important gotchas

- **Browser is non-headless by design** (`headless=False` in both scrapers) so LinkedIn 2FA/CAPTCHA can be solved manually in the window. Login waits up to ~3 min for a logged-in state. The persistent profile dirs (`browser_data/`, `browser_data_indeed/`) keep you logged in between runs — deleting them forces a fresh login.
- **Search and auto-apply each open their own browser context and log in separately.** They run sequentially, so the persistent profile isn't opened twice at once — but don't try to parallelise them.
- **Selectors are brittle.** LinkedIn changes DOM frequently. The scraper uses long comma-lists of fallback selectors and scroll tricks (`mouse.wheel` to trigger lazy-load on the recommendations feed). Expect to update selectors when scraping breaks.
- **LLM is optional and off by default.** `llm_settings.enabled: false` skips fit analysis (then *every* title/location match is notified). `form_fill_model` blank skips LLM form-filling. Requires a running local [Ollama](https://ollama.com/).
- **The fit analyzer and the form-fill analyzer are two separate `JobAnalyzer` instances** with different models (large model for analysis, small for forms, large again for open-ended form questions via `large_model`).
- **Indeed jobs are never auto-applied** — `auto_apply_to_jobs` routes any `source != "linkedin"` straight to the manual queue.
- **`config.yaml` model names are user-chosen** and may differ from what's installed in Ollama; verify with `ollama list` before assuming a model exists.

## Conventions

- Python `asyncio` throughout the scrapers; `main.run_bot()` is async, wrapped by `job_wrapper()` for the scheduler.
- Logging goes to both `bot.log` and stdout. Console-unsafe Unicode is stripped with `.encode("ascii","replace")` before printing (Windows console).
- Prefer extending the existing config-driven answer maps over hardcoding new form answers in `scraper.py`.

## Known improvement opportunities (not yet done)

- `requirements.txt` has no version pins.
- `headless` and per-run `max_jobs` are not exposed as config in a unified place; headless is hardcoded.
- `get_company_contacts` only builds a search URL; it doesn't actually scrape contacts (the docstring acknowledges this).
- Lots of broad `except Exception` / bare `except:` swallowing — intentional for resilience against DOM changes, but makes debugging harder.
