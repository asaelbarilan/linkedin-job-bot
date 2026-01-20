import ollama
import PyPDF2
import os

class JobAnalyzer:
    def __init__(self, model_name="llama3", cv_path="cv.pdf"):
        self.model_name = model_name
        self.cv_path = cv_path
        self.cv_text = self._read_cv()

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

    async def analyze_fit(self, job_title, job_description):
        if not self.cv_text:
            return False, "CV not loaded, skipping analysis.", "", ""

        prompt = f"""
        You are an expert recruiter. Compare the candidate's CV with the job description below.
        
        CANDIDATE CV:
        {self.cv_text}
        
        JOB TITLE: {job_title}
        JOB DESCRIPTION:
        {job_description}
        
        Based on the above, analyze the fit.
        
        Respond ONLY in the following JSON format:
        {{
            "fit_score": (a number from 0 to 10),
            "reasoning": (a brief explanation of why you gave this score),
            "missing_skills": (list what is missing in the CV that the job requires),
            "improvement_suggestions": (stuff the candidate can add to their CV or improve to fit better),
            "is_good_fit": (true if score >= 7, else false)
        }}
        """
        
        try:
            response = ollama.chat(model=self.model_name, messages=[
                {'role': 'user', 'content': prompt}
            ])
            
            import json
            content = response['message']['content']
            start = content.find('{')
            end = content.rfind('EndOfJson') if 'EndOfJson' in content else content.rfind('}') + 1
            if start != -1 and end != -1:
                result = json.loads(content[start:end])
                return (
                    result.get("is_good_fit", False), 
                    result.get("reasoning", "No reasoning provided."),
                    result.get("missing_skills", "None identified."),
                    result.get("improvement_suggestions", "None identified.")
                )
            
            return False, "Could not parse LLM response.", "", ""
        except Exception as e:
            print(f"LLM Error: {e}")
            return False, f"LLM failed: {str(e)}", "", ""

