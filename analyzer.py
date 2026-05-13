import sys
import base64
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
            )
            result = response["message"]["content"].strip()
            print(f"  [Vision] {result[:120]}")
            return result
        except Exception as e:
            print(f"  [Vision] Error: {e}")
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
            
            return False, "Parse error", "", "", False, ""
        except Exception as e:
            print(f"LLM Error: {e}")
            return False, f"Error: {str(e)}", "", "", False, ""

