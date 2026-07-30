import sys
import base64
import json
import ollama
import PyPDF2
import os

# Ensure Unicode works on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

class JobAnalyzer:
    def __init__(self, model_name="llama3", cv_path="cv.pdf", vision_model=None, large_model=None):
        self.model_name = model_name          # fast/small model for simple form questions
        self.large_model = large_model        # large model for open-ended questions (optional)
        self.vision_model = vision_model      # multimodal model (e.g. gemma3:4b)
        self.cv_path = cv_path
        self.cv_text = self._read_cv()
        self._form_answer_cache: dict[str, str] = {}  # cache per session

    @staticmethod
    def _unload_models(*model_names):
        """Free local model memory before switching between vision and text."""
        seen = set()
        for model_name in model_names:
            normalized = str(model_name or "").strip()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            try:
                ollama.chat(
                    model=normalized,
                    messages=[],
                    keep_alive=0,
                )
            except Exception:
                pass

    @staticmethod
    def _validate_application_plan(plan, interactive_elements):
        """Reject unsafe or structurally impossible vision-agent actions."""
        action = str(plan.get("action") or "").strip().lower()
        if action in {
            "scroll_down",
            "scroll_up",
            "wait",
            "blocked",
            "success",
        }:
            return True, ""

        element_id = str(plan.get("element_id") or "")
        candidate = next(
            (
                item
                for item in interactive_elements
                if str(item.get("id") or "") == element_id
            ),
            None,
        )
        if candidate is None:
            return False, "the selected element id does not exist"
        if candidate.get("disabled"):
            return False, "the selected element is disabled"

        tag = str(candidate.get("tag") or "").strip().lower()
        control_type = str(candidate.get("type") or "").strip().lower()
        label = str(candidate.get("label") or "").strip().lower()
        screen_state = str(plan.get("screen_state") or "").strip().lower()
        if screen_state == "blocked" and action not in {"blocked", "wait"}:
            return False, "a blocked screen cannot perform an interactive action"
        navigation_markers = (
            "search",
            "share",
            "save job",
            "language",
            "similar job",
            "back to search",
        )
        security_markers = (
            "unlock account",
            "forgot password",
            "reset password",
            "account recovery",
            "recover account",
        )
        if any(marker in label for marker in security_markers):
            return False, "account recovery actions require manual approval"

        if action == "fill":
            if screen_state == "job_page":
                return False, "a job-description page should not be filled"
            if tag not in {"input", "textarea"}:
                return False, f"a {tag or 'non-form'} element cannot be filled"
            if control_type in {
                "button",
                "submit",
                "checkbox",
                "radio",
                "file",
                "password",
                "hidden",
            }:
                return False, f"an input of type {control_type} cannot be filled"
            if any(marker in label for marker in navigation_markers):
                return False, "search or navigation controls are not application fields"

        if action == "click" and any(
            marker in label for marker in navigation_markers
        ):
            return False, "search or navigation controls do not advance the application"
        if action == "click" and screen_state == "job_page":
            start_markers = (
                "apply",
                "submit resume",
                "start application",
                "continue application",
            )
            has_start_action = any(
                any(
                    marker in str(item.get("label") or "").lower()
                    for marker in start_markers
                )
                for item in interactive_elements
                if not item.get("disabled")
            )
            if not any(marker in label for marker in start_markers):
                if not ("sign in" in label and not has_start_action):
                    return False, (
                        "a job-page click must start the application"
                    )
        return True, ""

    def _read_cv(self):
        if not os.path.exists(self.cv_path):
            print(f"Warning: CV not found at {self.cv_path}")
            return ""
        
        try:
            text = ""
            with open(self.cv_path, "rb") as f:
                reader = PyPDF2.PdfReader(f)
                for page in reader.pages:
                    text += page.extract_text()
            
            if text.strip():
                print(f"Successfully loaded CV: {len(text)} characters found.")
            else:
                print(f"Warning: CV was loaded but appears to be empty (is it a scanned image?).")
            return text
        except Exception as e:
            print(f"Error reading CV: {e}")
            return ""

    @staticmethod
    def _is_open_ended(question: str) -> bool:
        """
        Return True if the question looks like a free-text / open-ended question
        rather than a simple yes/no, number, URL, or city lookup.
        """
        q = question.strip().lower()
        # Simple types: yes/no patterns
        yes_no_kws = [
            "are you", "do you", "have you", "can you", "will you", "did you",
            "is your", "were you", "authorized", "eligible", "sponsorship",
            "require visa", "relocate", "remote", "hybrid", "onsite",
        ]
        if any(q.startswith(kw) or kw in q for kw in yes_no_kws):
            return False
        # Simple types: years / numbers
        if any(kw in q for kw in ["how many year", "years of experience", "years experience", "year of exp"]):
            return False
        # Simple types: city / location
        if any(kw in q for kw in ["city", "location", "where are you based", "current city"]):
            return False
        # Simple types: URLs
        if any(kw in q for kw in ["linkedin", "github", "portfolio", "website", "url", "profile link"]):
            return False
        # Simple types: name / contact
        if any(kw in q for kw in ["first name", "last name", "full name", "email", "phone", "mobile"]):
            return False
        # If none of the above matched → open-ended
        return True

    async def answer_form_question(self, question: str) -> str | None:
        """
        Answer a LinkedIn Easy Apply form question based on the CV.
        - Simple questions (yes/no, number, URL) → fast small model (self.model_name)
        - Open-ended / free-text questions → large reasoning model (self.large_model) if configured
        Returns a short answer or None on failure.
        Results are cached so the same question is only sent to the LLM once.
        """
        key = question.strip().lower()
        if key in self._form_answer_cache:
            cached = self._form_answer_cache[key]
            print(f"  [LLM Form] (cached) '{question[:60]}' → '{cached}'")
            return cached

        if not self.cv_text:
            return None

        open_ended = self._is_open_ended(question)
        model_to_use = (self.large_model if open_ended and self.large_model else self.model_name)

        model_label = "LLM-Large" if open_ended else "LLM-Form"
        prompt = f"""You are filling in a job application form for a Data Scientist candidate based in Tel Aviv, Israel.
Answer the question below using the most appropriate format — match what the question actually asks for:

- Yes/No question → "Yes" or "No"
- Years of experience → a number only (e.g. "5")
- City/location → city name only (e.g. "Tel Aviv")
- URL field → URL only
- Short factual question → one word or short phrase
- Open-ended / descriptive question → 1-2 concise professional sentences in first person

NEVER return an empty answer. Do NOT explain or add commentary — return only the answer itself.

Question: {question}

Candidate CV:
{self.cv_text[:5000]}

        Answer:"""

        try:
            if self.vision_model != model_to_use:
                self._unload_models(self.vision_model)
            response = ollama.chat(
                model=model_to_use,
                messages=[{"role": "user", "content": prompt}],
            )
            answer = response["message"]["content"].strip().split("\n")[0].strip()
            self._form_answer_cache[key] = answer
            print(f"  [{model_label}] '{question[:70]}' → '{answer[:100]}'")
            return answer
        except Exception as e:
            print(f"  [LLM Form] Error answering question (model={model_to_use}): {e}")
            return None

    async def analyze_screenshot(self, screenshot_bytes: bytes, task: str) -> str | None:
        """
        Send a page screenshot to the vision model and ask it what to do next.
        Uses vision_model (e.g. gemma3:4b). Falls back to None if not configured.

        task examples:
          "What form fields are visible and what should I fill in each one?"
          "What button should I click to proceed with the application?"
        """
        if not self.vision_model:
            return None
        try:
            self._unload_models(
                *(
                    model
                    for model in (self.model_name, self.large_model)
                    if model != self.vision_model
                )
            )
            img_b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
            prompt = (
                f"You are helping fill out a job application form.\n"
                f"CV summary: {self.cv_text[:1500]}\n\n"
                f"Task: {task}\n\n"
                f"Be concise. Return only actionable instructions."
            )
            response = ollama.chat(
                model=self.vision_model,
                messages=[{
                    "role": "user",
                    "content": prompt,
                    "images": [img_b64],
                }],
                options={"temperature": 0.1},
            )
            result = response["message"]["content"].strip()
            print(f"  [Vision] {result[:120]}")
            return result
        except Exception as e:
            print(f"  [Vision] Error: {e}")
            return None

    async def plan_application_screen(
        self,
        screenshot_bytes: bytes,
        interactive_elements: list[dict],
    ) -> dict | None:
        """Choose one safe UI action from a screenshot and tagged DOM elements."""
        if not self.vision_model:
            return None
        try:
            self._unload_models(
                *(
                    model
                    for model in (self.model_name, self.large_model)
                    if model != self.vision_model
                )
            )
            img_b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
            candidates = json.dumps(
                interactive_elements[:100],
                ensure_ascii=False,
            )
            prompt = f"""You are controlling a job-application browser.
Study the screenshot and the visible interactive-element list below.
Choose exactly ONE next action that advances the application shown on screen.

Return JSON only:
{{
  "screen_state": "job_page|application_form|review|success|blocked",
  "action": "click|fill|scroll_down|scroll_up|wait|blocked|success",
  "element_id": "the exact id from the list, or empty",
  "question": "the field question when action is fill, otherwise empty",
  "reason": "one short sentence"
}}

Rules:
- On a job-description page, click the visible control that starts the
  application, even if the site calls it Apply, Submit Resume, Continue, or
  something else.
- On an application form, choose an empty field or the control that advances
  to the next step.
- Do not choose search, navigation, share, save, language, similar-job, or
  sign-in controls unless sign-in is the only way to continue.
- Never choose a CAPTCHA, password field, or final application submission.
- Use only an element_id present in the list. Do not invent coordinates.
- If the needed control is below the viewport, return scroll_down.

Visible elements:
{candidates}
"""
            response = ollama.chat(
                model=self.vision_model,
                messages=[
                    {
                        "role": "user",
                        "content": prompt,
                        "images": [img_b64],
                    }
                ],
                format="json",
                options={"temperature": 0.1},
            )
            content = response["message"]["content"].strip()
            start = content.find("{")
            end = content.rfind("}") + 1
            if start < 0 or end <= start:
                return None
            plan = json.loads(content[start:end])
            action = str(plan.get("action", "")).strip().lower()
            allowed = {
                "click",
                "fill",
                "scroll_down",
                "scroll_up",
                "wait",
                "blocked",
                "success",
            }
            if action not in allowed:
                return None
            plan["action"] = action
            valid, rejection = self._validate_application_plan(
                plan, interactive_elements
            )
            if not valid:
                print(
                    "  [Vision Validator] Rejected plan: "
                    f"{rejection}."
                )
                return None
            print(
                f"  [Vision Agent:{self.vision_model}] "
                f"{action} {plan.get('element_id', '')} — "
                f"{str(plan.get('reason', ''))[:120]}"
            )
            return plan
        except Exception as e:
            print(f"  [Vision Agent] Error (model={self.vision_model}): {e}")
            return None

    async def analyze_fit(self, job_title, job_description):
        if not self.cv_text:
            return False, "CV not loaded, skipping analysis.", "", "", False, ""

        prompt = f"""
        Analyze the fit between this CV and Job. 
        Distinguish strictly between Hard Requirements (Degree, Years of Experience, Location, Citizenship/Visa) and Fixable Skills (Libraries, specific Tools, domain knowledge that can be learned quickly).
        
        - Hard Requirements: If the user lacks these, it is a HARD GAP. 
        - Fixable Skills: If the user lacks these, it is a FIXABLE GAP.
        
        IMPORTANT RULES: 
        1. The CV and Job Description are TRUNCATED. If a requirement is not explicitly mentioned as missing in the CV, do NOT assume it is a hard gap. 
        2. Assume the candidate might have it unless the CV explicitly contradicts it (e.g. Job requires PhD, CV says "Student").
        3. Favor recall: If unsure, mark as "Fixable" rather than "Hard Gap".
        4. EXPERIENCE TRUMPS DEGREE: If the job requires a Master's/MSc but the candidate has extensive relevant experience (more than the minimum years asked), treat the missing degree as a FIXABLE gap (or ignore it), NOT a hard gap.

        CV: {self.cv_text[:6000]} # Truncated to 6000
        JOB: {job_title} - {job_description[:6000]}

        Respond ONLY JSON:
        {{
            "fit_score": 0-10,
            "reasoning": "brief summary",
            "missing_hard_reqs": ["list unfixable things missing"],
            "fixable_skills": ["list libraries/tools to add"],
            "cv_tweak_guide": "how to change CV to fit",
            "is_good_fit": true/false (score >= 7 AND no missing hard reqs),
            "is_fixable": true/false (if missing ONLY fixable_skills and score >= 5. MUST BE FALSE if missing_hard_reqs is not empty)
        }}
        """
        
        try:
            response = ollama.chat(model=self.model_name, messages=[
                {'role': 'user', 'content': prompt}
            ])
            
            import json
            content = response['message']['content']
            start = content.find('{')
            end = content.rfind('}') + 1
            if start != -1 and end != -1:
                result = json.loads(content[start:end])
                
                # Enforce logic: If there are missing hard reqs, it cannot be fixable
                missing_hard = result.get("missing_hard_reqs", [])
                is_fixable = result.get("is_fixable", False)
                
                # If the LLM says it has missing hard reqs, force is_fixable to False
                if missing_hard and len(missing_hard) > 0:
                    is_fixable = False

                return (
                    result.get("is_good_fit", False), 
                    result.get("reasoning", "N/A"),
                    ", ".join(missing_hard),
                    ", ".join(result.get("fixable_skills", [])),
                    is_fixable,
                    result.get("cv_tweak_guide", "N/A")
                )
            
            # Use the "LLM failed" sentinel so main.py retries on the next run
            # instead of permanently marking the job as seen.
            return False, "LLM failed: could not parse response", "", "", False, ""
        except Exception as e:
            print(f"LLM Error: {e}")
            return False, f"LLM failed: {str(e)}", "", "", False, ""
