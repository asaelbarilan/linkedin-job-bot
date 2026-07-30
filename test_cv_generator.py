import tempfile
import unittest
import json
import sys
from types import ModuleType
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import MagicMock, patch

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

try:
    import PyPDF2 as pdf
except ImportError:
    import pypdf as pdf

from cv_generator import TailoredCVError, TailoredCVGenerator


def make_source_pdf(path: Path, text: str):
    doc = canvas.Canvas(str(path), pagesize=A4)
    text_object = doc.beginText(40, A4[1] - 40)
    for line in text.splitlines():
        text_object.textLine(line)
    doc.drawText(text_object)
    doc.save()


class TailoredCVGeneratorTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.master_path = root / "master.pdf"
        self.base_path = root / "base.pdf"
        self.key_path = root / "openai_api_key.txt"
        self.baseline_path = root / "cv_baseline.json"
        self.key_path.write_text("sk-test-not-a-real-key-1234567890", encoding="utf-8")
        make_source_pdf(
            self.master_path,
            (
                "Asael Bar Ilan career evidence\n"
                "Freelance Data Scientist February - April 2026\n"
                "Wonderful Data Scientist July 2025 - January 2026\n"
                "Improved gender classification F1 from 80% to 95%.\n"
                "Built scalable RAG and a multimodal end-of-turn model.\n"
                "Rural Senses Freelance Data Scientist April - May 2025\n"
                "Gracefall Freelance Data Scientist July - September 2024\n"
                "Improved real-time fall detection F1 from 88% to 97%.\n"
                "Shekel Brainweigh Algorithm Developer 2022 - 2024\n"
                "Built a Random Forest error classifier with approximately 90% accuracy.\n"
                "Corrected approximately 30% inaccurate weights, close to 100% correct.\n"
                "Mprest Algorithm Developer 2018 - 2022\n"
                "Python Go AWS GCP Kubernetes Docker SQL PyTorch\n"
                "End-to-end ownership included research, feature engineering, "
                "model validation, production deployment, monitoring, and iteration.\n"
                "Classical machine learning evidence includes Random Forest, "
                "classification, clustering, threshold tuning, and statistical testing.\n"
                "Production engineering evidence includes Python, Go, cloud services, "
                "containers, inference services, and production databases.\n"
                "Time-series evidence includes forecasting, classification, signal "
                "processing, state transitions, and system identification."
            ),
        )
        make_source_pdf(
            self.base_path,
            (
                "2017 B.Sc. in Physics Hebrew University of Jerusalem\n"
                "2020 Data Science Course Yandex"
            ),
        )
        baseline = self.sample_payload()
        baseline.pop("fit_analysis")
        self.baseline_path.write_text(
            json.dumps(baseline), encoding="utf-8"
        )
        self.generator = TailoredCVGenerator(
            career_document_path=self.master_path,
            base_cv_path=self.base_path,
            output_dir=root / "out",
            model_name="test-model",
            api_key_path=self.key_path,
            personal_info={
                "email": "asael@example.com",
                "phone": "+972-50-0000000",
                "linkedin_url": "https://www.linkedin.com/in/asaelbarilan",
                "github_url": "https://github.com/asaelbarilan",
                "professional_title": "Senior Data Scientist, Algorithm Developer",
                "languages": {
                    "Hebrew": "Native",
                    "English": "High Proficiency",
                },
            },
            max_pages=1,
            baseline_cv_json_path=self.baseline_path,
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def sample_payload(self):
        return {
            "fit_analysis": {
                "fit_score": 8,
                "verdict": "good_match",
                "rationale": "Strong production machine-learning alignment with fixable domain gaps.",
                "matching_strengths": [
                    "Production machine-learning ownership",
                    "Time-series and retrieval experience",
                ],
                "fixable_gaps": ["Role-specific domain terminology"],
                "hard_gaps": [],
            },
            "headline": "Data Scientist | Algorithm Developer",
            "professional_summary": (
                "Data Scientist and Algorithm Developer with production experience "
                "across machine learning, time series, and retrieval systems."
            ),
            "skills": [
                "Python",
                "Machine Learning",
                "PyTorch",
                "Random Forest",
                "RAG",
                "AWS",
                "GCP",
                "Kubernetes",
                "Docker",
                "SQL",
            ],
            "experience": [
                {
                    "company": "Ivrit.ai",
                    "title": "Freelance Data Scientist",
                    "dates": "February - April 2026",
                    "location": "",
                    "bullets": [
                        "Built Hebrew speech-model training and preprocessing workflows.",
                        "Developed text normalization and audio resampling pipelines.",
                    ],
                },
                {
                    "company": "Wonderful",
                    "title": "Data Scientist",
                    "dates": "July 2025 - January 2026",
                    "location": "",
                    "bullets": [
                        "Gender Classification: Improved gender classification F1 from 80% to 95%.",
                        "Built scalable RAG and a multimodal end-of-turn model.",
                        "Deployed production machine-learning services on Kubernetes.",
                        "Evaluated retrieval quality, latency, and token use.",
                    ],
                },
                {
                    "company": "Rural Senses",
                    "title": "Freelance Data Scientist",
                    "dates": "April - May 2025",
                    "location": "",
                    "bullets": [
                        "Built a multi-agent workflow for customer-knowledge summarization."
                    ],
                },
                {
                    "company": "Gracefall",
                    "title": "Freelance Data Scientist",
                    "dates": "July - September 2024",
                    "location": "",
                    "bullets": [
                        "Improved real-time fall-detection F1 from 88% to 97%.",
                        "Owned feature engineering, validation, and Random Forest modeling.",
                    ],
                },
                {
                    "company": "Shekel Brainweigh",
                    "title": "Algorithm Developer",
                    "dates": "2022 - 2024",
                    "location": "",
                    "bullets": [
                        "Built a Random Forest error classifier with approximately 90% accuracy.",
                        "Corrected approximately 30% inaccurate weights, bringing the database close to 100% correct.",
                        "Developed production Go signal-processing algorithms.",
                    ],
                },
                {
                    "company": "Mprest",
                    "title": "Algorithm Developer",
                    "dates": "2018 - 2022",
                    "location": "",
                    "bullets": [
                        "Developed production algorithms for energy and time-series systems.",
                        "Built forecasting and peak-shaving optimization approaches.",
                    ],
                },
            ],
            "projects": [
                {
                    "name": "Autonomous Drone",
                    "description": "Built a natural-language mission planner with local LLMs, computer vision, and behavior trees.",
                },
                {
                    "name": "Multi-Agent Development",
                    "description": "Developed supervisor, solver, and reviewer workflows for collaborative application creation.",
                },
            ],
            "education": [
                {
                    "credential": "B.Sc. in Physics",
                    "institution": "Hebrew University of Jerusalem",
                    "year": "2017",
                },
                {
                    "credential": "Data Science Course",
                    "institution": "Yandex",
                    "year": "2020",
                },
            ],
            "publication": "Co-author, Tighten the Lasso: A Convex Hull Volume-based Anomaly Detection Method.",
        }

    def sample_gap_plan(self):
        requirements = []
        for index in range(8):
            requirements.append(
                {
                    "requirement": (
                        "Own production machine-learning models."
                        if index == 0
                        else f"Verified job requirement {index + 1}."
                    ),
                    "category": (
                        "responsibility" if index < 5 else "qualification"
                    ),
                    "status": "already_covered",
                    "source_evidence": [],
                    "target_company": "",
                    "target_workstream": "",
                    "addition": "",
                    "skill_additions": [],
                }
            )
        return {
            "fit_analysis": self.sample_payload()["fit_analysis"],
            "requirements": requirements,
        }

    def test_rendered_pdf_is_readable_and_within_page_limit(self):
        output = Path(self.temp_dir.name) / "tailored.pdf"
        page_count = self.generator.render_payload(
            self.sample_payload(), output, target_role="Senior Data Scientist"
        )
        self.assertTrue(output.is_file())
        self.assertEqual(page_count, 1)
        with output.open("rb") as stream:
            reader = pdf.PdfReader(stream)
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("ASAEL BAR ILAN", text)
        self.assertIn("Wonderful", text)
        self.assertRegex(text, r"80% to\s+95%")
        self.assertIn("B.Sc. in Physics", text)

    def test_validator_blocks_new_numeric_claims(self):
        payload = self.sample_payload()
        payload["experience"][0]["bullets"].append(
            "Reduced latency by 73%."
        )
        with self.assertRaisesRegex(TailoredCVError, "Unsupported numeric claims"):
            self.generator._clean_payload(payload)

    def test_slug_removes_path_characters(self):
        self.assertEqual(
            self.generator._slug("../../Company: AI/R&D", "company"),
            "company-ai-r-d",
        )

    def test_key_loader_accepts_plain_key_without_logging_it(self):
        self.assertEqual(
            self.generator._load_openai_api_key(self.key_path),
            "sk-test-not-a-real-key-1234567890",
        )

    def test_openai_call_uses_sol_high_reasoning_and_structured_output(self):
        expected = self.sample_gap_plan()
        response = SimpleNamespace(output_text=__import__("json").dumps(expected))
        fake_openai = ModuleType("openai")
        client_class = MagicMock()
        fake_openai.OpenAI = client_class
        with patch.dict(sys.modules, {"openai": fake_openai}):
            client_class.return_value.responses.create.return_value = response
            actual = self.generator._call_model("Tailor this CV")

        self.assertEqual(expected, actual)
        client_class.assert_called_once_with(
            api_key="sk-test-not-a-real-key-1234567890"
        )
        request = client_class.return_value.responses.create.call_args.kwargs
        self.assertEqual("test-model", request["model"])
        self.assertEqual({"effort": "high"}, request["reasoning"])
        self.assertFalse(request["store"])
        self.assertTrue(request["text"]["format"]["strict"])
        self.assertEqual("json_schema", request["text"]["format"]["type"])

    def test_fit_analysis_is_cleaned_and_bounded(self):
        fit = self.generator._clean_fit_analysis(
            self.sample_payload()["fit_analysis"]
        )
        self.assertEqual(8, fit["fit_score"])
        self.assertEqual("good_match", fit["verdict"])
        self.assertFalse(fit["hard_gaps"])

    def test_validator_rejects_renamed_canonical_workstream(self):
        self.generator.canonical_workstreams = {
            "wonderful": ("Real-Time Hebrew Gender Classification",)
        }
        with self.assertRaisesRegex(
            TailoredCVError, "Canonical content validation failed"
        ):
            self.generator._clean_payload(self.sample_payload())

    def test_validator_rejects_unapproved_project_name(self):
        self.generator.canonical_projects = (
            "Autonomous Drone Mission Planning",
        )
        with self.assertRaisesRegex(
            TailoredCVError, "unclear/unapproved selected-project names"
        ):
            self.generator._clean_payload(self.sample_payload())

    def test_validator_rejects_excessively_long_experience_bullet(self):
        payload = self.sample_payload()
        payload["experience"][0]["bullets"][0] = (
            "Hebrew TTS: " + "source-supported technical detail " * 20
        )
        with self.assertRaisesRegex(
            TailoredCVError, "Experience bullet exceeds 460 characters"
        ):
            self.generator._clean_payload(payload)

    def test_prompt_uses_locked_baseline_instead_of_rewriting_cv(self):
        prompt = self.generator._prompt(
            {"title": "Data Scientist", "company": "Example"}
        )
        self.assertIn("LOCKED BASELINE CV - DO NOT REWRITE OR DELETE", prompt)
        self.assertIn(
            "Gender Classification: Improved gender classification",
            prompt,
        )

    def test_gap_plan_appends_supported_evidence_without_deleting_text(self):
        raw = self.sample_gap_plan()
        raw["requirements"][0] = {
            "requirement": "Own model monitoring and iteration.",
            "category": "responsibility",
            "status": "add_supported_evidence",
            "source_evidence": [
                "production deployment, monitoring, and iteration"
            ],
            "target_company": "Wonderful",
            "target_workstream": "Gender Classification",
            "addition": "Owned production deployment, monitoring, and iteration.",
            "skill_additions": [],
        }
        plan = self.generator._clean_gap_plan(raw)
        result = self.generator._apply_gap_plan(plan)
        original = self.generator.baseline_payload["experience"][1]["bullets"][0]
        edited = result["experience"][1]["bullets"][0]
        self.assertTrue(edited.startswith(original))
        self.assertIn("Owned production deployment", edited)
        change_log = self.generator._build_change_log(plan, result)
        self.assertEqual(original, change_log[0]["original_text"])
        self.assertEqual(edited, change_log[0]["proposed_text"])
        self.assertEqual(
            "Own model monitoring and iteration.",
            change_log[0]["job_requirement_addressed"],
        )
        self.assertEqual(
            ["production deployment, monitoring, and iteration"],
            change_log[0]["evidence_source"],
        )
        self.assertLessEqual(
            self.generator._change_budget(result)[
                "added_character_percentage"
            ],
            15.0,
        )

    def test_gap_plan_requires_eight_to_twelve_priorities(self):
        raw = self.sample_gap_plan()
        raw["requirements"] = raw["requirements"][:7]
        with self.assertRaisesRegex(
            TailoredCVError, "prioritize 8-12 job requirements"
        ):
            self.generator._clean_gap_plan(raw)

    def test_change_budget_rejects_more_than_fifteen_percent_of_bullets(self):
        payload = json.loads(json.dumps(self.generator.baseline_payload))
        changed = 0
        for role in payload["experience"]:
            for index, bullet in enumerate(role["bullets"]):
                if changed >= 3:
                    break
                role["bullets"][index] = bullet + " Added evidence."
                changed += 1
            if changed >= 3:
                break
        with self.assertRaisesRegex(
            TailoredCVError, "changed too many bullets"
        ):
            self.generator._validate_change_budget(payload)

    def test_project_baseline_contains_hexion_evidence_and_publication(self):
        baseline = json.loads(
            (Path(__file__).parent / "cv_baseline.json").read_text(
                encoding="utf-8"
            )
        )
        text = json.dumps(baseline, ensure_ascii=False)
        for expected in (
            "streaming-audio classifier",
            "end-to-end development",
            "XGBoost",
            "shelf-sensor time-series",
            "electrical-network time-series",
            "Tighten the Lasso",
        ):
            self.assertIn(expected, text)
        self.assertNotIn("0.5-second", text)
        self.assertNotIn("500-600-example", text)
        project_names = [project["name"] for project in baseline["projects"]]
        self.assertEqual(
            [
                "Autonomous Drone Mission Planning",
                "Multi-Agent System for App Creation",
                "Climate Change Forecasting",
            ],
            project_names,
        )
        self.assertNotIn("PlanTrip", text)
        self.assertNotIn("Hebrew TTS with Ivrit.ai (F5)", project_names)

    def test_gap_plan_rejects_unsupported_skill_addition(self):
        raw = self.sample_gap_plan()
        raw["requirements"][0] = {
            "requirement": "Use LightGBM.",
            "category": "qualification",
            "status": "add_supported_evidence",
            "source_evidence": [
                "production deployment, monitoring, and iteration"
            ],
            "target_company": "Wonderful",
            "target_workstream": "Gender Classification",
            "addition": "Used LightGBM for production classification.",
            "skill_additions": ["LightGBM"],
        }
        with self.assertRaisesRegex(
            TailoredCVError, "Skill addition is not explicitly present"
        ):
            self.generator._clean_gap_plan(raw)

    def test_validator_rejects_vague_wording(self):
        payload = self.sample_payload()
        payload["experience"][0]["bullets"][0] = (
            "Hebrew TTS: Worked on various machine-learning tasks."
        )
        with self.assertRaisesRegex(TailoredCVError, "Vague CV wording"):
            self.generator._clean_payload(payload)

    def test_editor_validator_can_iterate_until_approved(self):
        rejected = {
            "approved": False,
            "quality_score": 8,
            "issues": [
                {
                    "field": "experience.Wonderful",
                    "problem": "A bullet is vague.",
                    "required_fix": "Name the model and measured outcome.",
                }
            ],
            "missing_or_weakened_claims": [],
            "unsupported_claims": [],
            "vague_phrases": [],
        }
        approved = {
            "approved": True,
            "quality_score": 9,
            "issues": [],
            "missing_or_weakened_claims": [],
            "unsupported_claims": [],
            "vague_phrases": [],
        }
        with (
            patch.object(
                self.generator,
                "_call_model",
                side_effect=[self.sample_gap_plan(), self.sample_gap_plan()],
            ) as editor,
            patch.object(
                self.generator,
                "_call_validator_model",
                side_effect=[rejected, approved],
            ) as validator,
        ):
            result = self.generator.generate_for_job(
                {
                    "id": "cycle-test",
                    "title": "Senior Data Scientist",
                    "company": "Example",
                    "location": "",
                    "link": "",
                    "description": "Production machine-learning role.",
                }
            )
        self.assertTrue(result.pdf_path.is_file())
        self.assertEqual(2, editor.call_count)
        self.assertEqual(2, validator.call_count)
        audit = __import__("json").loads(
            result.audit_path.read_text(encoding="utf-8")
        )
        self.assertEqual(2, audit["editing"]["cycles_used"])


if __name__ == "__main__":
    unittest.main()
