# LinkedIn Job Bot 🤖

A LinkedIn job hunting bot that searches daily, filters results, creates a
job-specific CV, and handles both LinkedIn Easy Apply and external company
application forms.

## Features

- **Automated daily search** — runs at a scheduled time, scrapes LinkedIn job search or your personalised recommendations feed
- **Smart filtering** — include/exclude keywords for job titles and locations; blocks irrelevant geographies
- **Telegram notifications** — sends new job listings with company, location, and direct link
- **Auto-apply (Easy Apply)** — fills multi-step LinkedIn Easy Apply forms automatically:
  - Answers yes/no, years-of-experience, city, URL fields from config
  - Routes open-ended questions to a larger LLM for thoughtful answers
  - Falls back to `personal_info` for name, LinkedIn URL, GitHub, phone, email
  - Unknown number fields default to `1` to avoid form validation failures
- **External applications** — detects Greenhouse, Lever, Ashby, Workday,
  SmartRecruiters, Comeet, Workable, Recruitee, Teamtailor, iCIMS, and BambooHR;
  fills supported fields, uploads the tailored CV, and handles multi-step forms
- **Submission validation** — stops on CAPTCHAs, account walls, unknown required
  questions, and unsupported controls; an application is counted only after an
  ATS confirmation is visible
- **Review/manual queues** — sends clear Telegram results when a form is ready
  for review or needs human action
- **AI fit analysis** *(optional)* — scores each job against your CV, distinguishes hard gaps from fixable ones, and suggests CV tweaks
- **Job-tailored CVs** *(optional)* — maps each job requirement to verified evidence, adds only missing source-backed details to a locked CV, renders the configured navy-sidebar PDF, and records a complete audit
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
| `cv_tailoring` | master career document, OpenAI key path, model, reasoning, page limit |
| `auto_apply` | enable auto-apply and set a per-run cap |
| `external_apply` | external ATS support, review/automatic mode, providers, and step limit |

### 4. Set up Ollama (local LLM)

Install [Ollama](https://ollama.com/), then pull the models you want:

```bash
ollama pull qwen2.5:3b       # fast model — simple form questions (yes/no, years)
ollama pull llama3            # large model — open-ended form questions & fit analysis
```

Set the model names in `config.yaml` under `llm_settings`.  
LLM features are **optional** — set `llm_settings.enabled: false` and leave `form_fill_model` blank to skip them entirely.

### Job-tailored CVs

Set `cv_tailoring.enabled: true`, point `career_document_path` at your detailed master PDF, set `baseline_cv_json_path` to the locked structured CV, and set `api_key_path` to a local file containing your OpenAI API key. Gap analysis uses `gpt-5.6-sol` through the OpenAI Responses API with explicit high reasoning. The key is loaded only at runtime and is never copied into config, logs, PDFs, or audit files.

This feature is independent of `llm_settings.enabled`: OpenAI provides the authoritative fit score and quality-critical CV tailoring, while local Ollama models remain optional for form answers and other legacy analysis.

For each title/location match, the bot now:

1. Caches the full job description under `output/job_cache/`; later tests use the cache unless `--refresh` is requested.
2. Uses GPT-5.6 Sol to prioritize the 8-12 most important requirements and assess each as already covered, missing but supported, or unsupported.
3. Requires each proposed addition to target an exact existing company/workstream and cite an exact excerpt from the master document, base CV, or locked baseline.
4. Applies additions in Python. Existing summary, chronology, bullets, projects, education, publication, metrics, and skills cannot be deleted or rewritten.
5. Produces a pre-PDF change log with original text, proposed text, addressed requirement, and exact evidence source.
6. Enforces a 15% maximum modification budget and rejects invented numbers, unsupported skills, vague wording, renamed workstreams, and non-exact evidence citations.
7. Runs an independent validator over the requirement map and change log. Up to `max_edit_cycles` targeted correction cycles are allowed; the whole CV is never regenerated.
8. Renders an ATS-safe PDF using the configured page limit and saves a JSON audit under `output/cvs/`. With `fixed_typography: true`, an overflowing edit is rejected instead of shrinking fonts.
9. Attaches the analysis and PDF to Telegram and auto-applies only when the fit threshold is met without a blocked hard gap.

`cv_baseline.json` is the stable human-reviewed CV. Tailoring is additive: a
model may append verified evidence or append missing source-supported skills,
but it cannot rename, merge, weaken, reorder, or remove baseline content. The
renderer uses an additional page rather than deleting content or shrinking the
approved full-size typography.

If tailoring fails, the bot logs the reason and safely falls back to `cv_path`.

You can also generate one CV manually without starting the scraper:

```cmd
python cv_generator.py --job-title "Senior Data Scientist" --company "Example" --job-description-file job.txt
```

To evaluate a live LinkedIn URL through the same scraper and OpenAI pipeline:

```cmd
python evaluate_job.py "https://www.linkedin.com/jobs/view/4407792165/"
```

The first run caches the description. Later runs use that local description and
do not revisit LinkedIn; pass `--refresh` only when you explicitly want to
replace the cache. Add `--telegram` to send the fit report and PDF to Telegram.
This command never submits an application.

### External company applications

To include non–Easy Apply LinkedIn jobs, set:

```yaml
auto_apply:
  enabled: true
  easy_apply_only: false

external_apply:
  enabled: true
  submit_mode: "review"
```

`review` fills each supported form, uploads that job's tailored PDF, saves a
screenshot under `output/application_reviews/`, and stops before the final
submit button. After validating several forms, change `submit_mode` to
`automatic` to permit final submission on recognized ATS providers.

Generic company forms remain review-only unless
`allow_generic_automatic_submit: true` is explicitly set. CAPTCHAs, sign-in
walls, unanswered required questions, and unrecognized controls are always sent
to the manual-action Telegram queue; the bot does not bypass them or invent an
answer.

With `allow_vision_agent: true`, the local `vision_model` screenshots each
unknown screen and selects a tagged visible control. The configured text model
answers form questions from the CV. Playwright executes one action, captures
the changed screen, and repeats. Password/account screens and the final submit
control remain policy gates.

External applicant accounts can use a runtime-only JSON file outside this
repository. Copy the structure from `job_accounts.example.json` to the path in
`external_apply.account_credentials_path`. Resolution is host-specific first,
then provider-specific, then `default`. Credential values are filled directly
by code: they are never printed, included in audit JSON, or sent to either
local model. Enable account sign-in, account creation, and required privacy
acknowledgements independently in `external_apply`.

Apple/Workday email verification, 2FA, and CAPTCHAs still require a person.
Successful sessions remain in the bot's persistent browser profile, so a
one-time verification normally does not need to be repeated while its cookies
remain valid.

To exercise the real local pipeline without submitting:

```cmd
python external_apply_e2e.py "LINKEDIN_JOB_URL" --model gpt-oss:20b --vision-model qwen3-vl:8b
```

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
Application type
   ├── Easy Apply ──► fill LinkedIn form ──► submit
   └── External ────► detect ATS ──► fill + validate
                                      ├── confirmed submit
                                      ├── ready-for-review queue
                                      └── manual-action queue
```

## Project structure

```
main.py              # Orchestrator: search → filter → notify → apply
scraper.py           # LinkedIn scraper + Easy Apply/external ATS automation
external_apply.py    # ATS detection, submission policy, and result types
account_credentials.py # runtime-only ATS credential selection
external_apply_e2e.py # non-submitting local vision/text agent E2E runner
scraper_indeed.py    # Indeed Playwright scraper
analyzer.py          # Ollama LLM wrapper (fit analysis + form answering)
cv_generator.py      # OpenAI tailoring, evidence validation, and PDF renderer
cv_baseline.json     # locked CV content; job tailoring may only add evidence
evaluate_job.py       # one-URL LinkedIn fit analysis + tailored CV command
database.py          # SQLite job tracking
telegram_bot.py      # Telegram notification sender
config.example.yaml  # Config template (copy to config.yaml)
secrets.example.json # Secrets template (copy to secrets.json)
```

## Configuration reference

See `config.example.yaml` for a fully annotated example with all available options.
