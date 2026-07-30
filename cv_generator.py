"""Generate evidence-based, job-tailored CV PDFs.

The career document is the source of truth. A locked structured CV is the
baseline. The language model performs requirement-by-requirement gap analysis
and proposes only source-backed additions; Python applies those additions
without allowing existing CV content to be removed or rewritten.
"""

from __future__ import annotations

import argparse
import copy
import html
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Flowable,
    Frame,
    HRFlowable,
    KeepTogether,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

try:
    import PyPDF2 as _pdf
except ImportError:  # The bundled Codex PDF runtime exposes the newer package.
    import pypdf as _pdf


NAVY = colors.HexColor("#18324A")
BLUE = colors.HexColor("#1976A3")
INK = colors.HexColor("#243342")
MUTED = colors.HexColor("#607080")
PALE_BLUE = colors.HexColor("#EAF3F8")
RULE = colors.HexColor("#C7D5DF")
SIDEBAR_NAVY = colors.HexColor("#294A6B")
ACCENT_BLUE = colors.HexColor("#7FA9C4")
BODY_INK = colors.HexColor("#252A2E")
SIDEBAR_TEXT = colors.HexColor("#EEF4F8")
SECTION_RULE = colors.HexColor("#B6C8D5")


class TailoredCVError(RuntimeError):
    """Raised when a safe tailored CV cannot be produced."""


@dataclass(frozen=True)
class TailoredCVResult:
    pdf_path: Path
    audit_path: Path
    page_count: int
    fit_analysis: dict[str, Any]


class SectionRule(Flowable):
    """Small blue rule used beneath section labels."""

    def __init__(self, width: float = 24 * mm):
        super().__init__()
        self.width = width
        self.height = 1.5 * mm
        self.keepWithNext = True

    def draw(self):
        self.canv.setStrokeColor(BLUE)
        self.canv.setLineWidth(1.8)
        self.canv.line(0, self.height / 2, self.width, self.height / 2)


class TailoredCVGenerator:
    """Add source-backed job evidence to a locked CV and render an ATS-safe PDF."""

    OUTPUT_SCHEMA = {
        "type": "object",
        "properties": {
            "fit_analysis": {
                "type": "object",
                "properties": {
                    "fit_score": {"type": "integer", "minimum": 0, "maximum": 10},
                    "verdict": {
                        "type": "string",
                        "enum": ["strong_match", "good_match", "stretch", "poor_match"],
                    },
                    "rationale": {"type": "string"},
                    "matching_strengths": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "fixable_gaps": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "hard_gaps": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": [
                    "fit_score",
                    "verdict",
                    "rationale",
                    "matching_strengths",
                    "fixable_gaps",
                    "hard_gaps",
                ],
                "additionalProperties": False,
            },
            "headline": {"type": "string"},
            "professional_summary": {"type": "string"},
            "skills": {"type": "array", "items": {"type": "string"}},
            "experience": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "company": {"type": "string"},
                        "title": {"type": "string"},
                        "dates": {"type": "string"},
                        "location": {"type": "string"},
                        "bullets": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                    "required": [
                        "company",
                        "title",
                        "dates",
                        "location",
                        "bullets",
                    ],
                    "additionalProperties": False,
                },
            },
            "projects": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "description": {"type": "string"},
                    },
                    "required": ["name", "description"],
                    "additionalProperties": False,
                },
            },
            "education": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "credential": {"type": "string"},
                        "institution": {"type": "string"},
                        "year": {"type": "string"},
                    },
                    "required": ["credential", "institution", "year"],
                    "additionalProperties": False,
                },
            },
            "publication": {"type": "string"},
        },
        "required": [
            "fit_analysis",
            "headline",
            "professional_summary",
            "skills",
            "experience",
            "projects",
            "education",
            "publication",
        ],
        "additionalProperties": False,
    }
    VALIDATOR_SCHEMA = {
        "type": "object",
        "properties": {
            "approved": {"type": "boolean"},
            "quality_score": {"type": "integer", "minimum": 0, "maximum": 10},
            "issues": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "field": {"type": "string"},
                        "problem": {"type": "string"},
                        "required_fix": {"type": "string"},
                    },
                    "required": ["field", "problem", "required_fix"],
                    "additionalProperties": False,
                },
            },
            "missing_or_weakened_claims": {
                "type": "array",
                "items": {"type": "string"},
            },
            "unsupported_claims": {
                "type": "array",
                "items": {"type": "string"},
            },
            "vague_phrases": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "required": [
            "approved",
            "quality_score",
            "issues",
            "missing_or_weakened_claims",
            "unsupported_claims",
            "vague_phrases",
        ],
        "additionalProperties": False,
    }
    GAP_ANALYSIS_SCHEMA = {
        "type": "object",
        "properties": {
            "fit_analysis": OUTPUT_SCHEMA["properties"]["fit_analysis"],
            "requirements": {
                "type": "array",
                "minItems": 8,
                "maxItems": 12,
                "items": {
                    "type": "object",
                    "properties": {
                        "requirement": {"type": "string"},
                        "category": {
                            "type": "string",
                            "enum": ["responsibility", "qualification"],
                        },
                        "status": {
                            "type": "string",
                            "enum": [
                                "already_covered",
                                "add_supported_evidence",
                                "unsupported",
                            ],
                        },
                        "source_evidence": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "target_company": {"type": "string"},
                        "target_workstream": {"type": "string"},
                        "addition": {"type": "string"},
                        "skill_additions": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                    "required": [
                        "requirement",
                        "category",
                        "status",
                        "source_evidence",
                        "target_company",
                        "target_workstream",
                        "addition",
                        "skill_additions",
                    ],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["fit_analysis", "requirements"],
        "additionalProperties": False,
    }

    def __init__(
        self,
        *,
        career_document_path: str | os.PathLike[str] | None,
        base_cv_path: str | os.PathLike[str] | None,
        output_dir: str | os.PathLike[str],
        model_name: str,
        api_key_path: str | os.PathLike[str] | None = None,
        reasoning_effort: str = "high",
        personal_info: dict[str, Any] | None = None,
        max_pages: int = 1,
        canonical_workstreams: dict[str, list[str]] | None = None,
        canonical_projects: list[str] | None = None,
        preserved_workstream_bodies: dict[str, str] | None = None,
        preserved_projects: list[dict[str, str]] | None = None,
        required_publication_title: str | None = None,
        max_edit_cycles: int = 10,
        job_cache_dir: str | os.PathLike[str] | None = None,
        baseline_cv_json_path: str | os.PathLike[str] | None = None,
        fixed_typography: bool = False,
    ):
        if not career_document_path:
            raise TailoredCVError("cv_tailoring.career_document_path is required")
        self.career_document_path = Path(career_document_path).expanduser().resolve()
        self.base_cv_path = (
            Path(base_cv_path).expanduser().resolve() if base_cv_path else None
        )
        self.output_dir = Path(output_dir).expanduser().resolve()
        self.model_name = str(model_name).strip()
        self.api_key_path = (
            Path(api_key_path).expanduser().resolve() if api_key_path else None
        )
        self.reasoning_effort = str(reasoning_effort).strip().lower()
        self.personal_info = personal_info or {}
        self.max_pages = max(1, int(max_pages))
        self.max_edit_cycles = min(10, max(1, int(max_edit_cycles)))
        self.job_cache_dir = (
            Path(job_cache_dir).expanduser().resolve()
            if job_cache_dir
            else (self.output_dir.parent / "job_cache").resolve()
        )
        self.baseline_cv_json_path = (
            Path(baseline_cv_json_path).expanduser().resolve()
            if baseline_cv_json_path
            else None
        )
        self.fixed_typography = bool(fixed_typography)
        self.canonical_workstreams: dict[str, tuple[str, ...]] = {}
        for employer, labels in (canonical_workstreams or {}).items():
            employer_key = self._plain_text(employer, 100).casefold()
            cleaned_labels = tuple(
                self._plain_text(label, 100)
                for label in (labels or [])
                if self._plain_text(label, 100)
            )
            if employer_key and cleaned_labels:
                self.canonical_workstreams[employer_key] = cleaned_labels
        self.canonical_projects = tuple(
            self._plain_text(name, 100)
            for name in (canonical_projects or [])
            if self._plain_text(name, 100)
        )
        self.preserved_workstream_bodies = {
            self._plain_text(name, 100): self._plain_text(body, 900)
            for name, body in (preserved_workstream_bodies or {}).items()
            if self._plain_text(name, 100) and self._plain_text(body, 900)
        }
        self.preserved_projects: list[dict[str, str]] = []
        for project in preserved_projects or []:
            if not isinstance(project, dict):
                continue
            name = self._plain_text(project.get("name"), 100)
            description = self._plain_text(project.get("description"), 900)
            if name and description:
                self.preserved_projects.append(
                    {"name": name, "description": description}
                )
        self.required_publication_title = self._plain_text(
            required_publication_title, 200
        )

        if not self.model_name:
            raise TailoredCVError("cv_tailoring.model_name is required")
        if not self.api_key_path:
            raise TailoredCVError("cv_tailoring.api_key_path is required")
        if not self.api_key_path.is_file():
            raise TailoredCVError(
                f"OpenAI API key file not found: {self.api_key_path}"
            )
        if self.reasoning_effort not in {
            "none",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
        }:
            raise TailoredCVError(
                f"Unsupported OpenAI reasoning effort: {self.reasoning_effort}"
            )
        if not self.career_document_path.is_file():
            raise TailoredCVError(
                f"Master career document not found: {self.career_document_path}"
            )
        if self.base_cv_path and not self.base_cv_path.is_file():
            raise TailoredCVError(f"Base CV not found: {self.base_cv_path}")
        if self.baseline_cv_json_path and not self.baseline_cv_json_path.is_file():
            raise TailoredCVError(
                f"Structured baseline CV not found: {self.baseline_cv_json_path}"
            )

        self.career_text = self._read_pdf(self.career_document_path)
        self.base_cv_text = self._read_pdf(self.base_cv_path) if self.base_cv_path else ""
        if len(self.career_text.strip()) < 500:
            raise TailoredCVError("Master career document contains too little readable text")

        self._source_numbers = self._number_tokens(
            f"{self.career_text}\n{self.base_cv_text}"
        )
        self.baseline_payload = self._load_baseline_payload()

    @staticmethod
    def _load_openai_api_key(path: Path) -> str:
        """Read an OpenAI key without ever logging or returning it to the UI."""
        try:
            raw = path.read_text(encoding="utf-8-sig").strip()
        except OSError as exc:
            raise TailoredCVError(f"Could not read OpenAI API key file: {path}") from exc

        if not raw:
            raise TailoredCVError(f"OpenAI API key file is empty: {path}")

        # Support a JSON secret file without exposing any value in an error.
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                for name in ("OPENAI_API_KEY", "openai_api_key", "api_key"):
                    value = parsed.get(name)
                    if isinstance(value, str) and value.strip():
                        return value.strip()
        except json.JSONDecodeError:
            pass

        # Support .env / KEY=value content.
        for line in raw.splitlines():
            candidate = line.strip()
            if not candidate or candidate.startswith("#"):
                continue
            match = re.match(
                r"(?:export\s+)?OPENAI_API_KEY\s*=\s*(.+)$",
                candidate,
                flags=re.IGNORECASE,
            )
            if match:
                return match.group(1).strip().strip("\"'")

        # Support a plain text file containing only the key (and optional notes).
        match = re.search(r"\bsk-[A-Za-z0-9_-]{20,}\b", raw)
        if match:
            return match.group(0)
        nonempty = [
            line.strip().strip("\"'")
            for line in raw.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        if len(nonempty) == 1 and len(nonempty[0]) >= 20:
            return nonempty[0]
        raise TailoredCVError(
            f"Could not identify an OpenAI API key in file: {path}"
        )

    @staticmethod
    def _read_pdf(path: Path | None) -> str:
        if path is None:
            return ""
        try:
            with path.open("rb") as stream:
                reader = _pdf.PdfReader(stream)
                pages = [(page.extract_text() or "").strip() for page in reader.pages]
        except Exception as exc:
            raise TailoredCVError(f"Could not read PDF {path}: {exc}") from exc
        return "\n\n".join(page for page in pages if page)

    def _load_baseline_payload(self) -> dict[str, Any]:
        if not self.baseline_cv_json_path:
            raise TailoredCVError(
                "cv_tailoring.baseline_cv_json_path is required for safe "
                "additive tailoring"
            )
        try:
            raw = json.loads(
                self.baseline_cv_json_path.read_text(encoding="utf-8-sig")
            )
        except (OSError, json.JSONDecodeError) as exc:
            raise TailoredCVError(
                f"Could not read structured baseline CV "
                f"{self.baseline_cv_json_path}: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise TailoredCVError("Structured baseline CV must be a JSON object")
        return self._clean_payload(raw)

    @staticmethod
    def _plain_text(value: Any, max_length: int = 1000) -> str:
        text = " ".join(str(value or "").split())
        # LinkedIn sometimes injects invisible bidirectional controls into
        # titles, companies, and locations. They are not CV content and can
        # also break Windows consoles using a legacy code page.
        text = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text)
        replacements = {
            "\u2010": "-",
            "\u2011": "-",
            "\u2012": "-",
            "\u2013": "-",
            "\u2014": "-",
            "\u2212": "-",
            "\u00a0": " ",
        }
        for source, target in replacements.items():
            text = text.replace(source, target)
        return text[:max_length].strip()

    @staticmethod
    def _number_tokens(text: str) -> set[str]:
        # Numeric claims are the highest-risk hallucinations in a CV. Normalize
        # punctuation so "95%" and "95 percent" share the token "95".
        return set(re.findall(r"(?<![A-Za-z])\d+(?:\.\d+)?", text or ""))

    @staticmethod
    def _extract_json(content: str) -> dict[str, Any]:
        content = (content or "").strip()
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            start = content.find("{")
            end = content.rfind("}")
            if start < 0 or end <= start:
                raise TailoredCVError("The tailoring model did not return JSON")
            try:
                parsed = json.loads(content[start : end + 1])
            except json.JSONDecodeError as exc:
                raise TailoredCVError(f"Invalid JSON from tailoring model: {exc}") from exc
        if not isinstance(parsed, dict):
            raise TailoredCVError("Tailoring model response must be a JSON object")
        return parsed

    def _prompt(self, job: dict[str, Any], correction: str = "") -> str:
        title = self._plain_text(job.get("title"), 180)
        company = self._plain_text(job.get("company"), 180)
        location = self._plain_text(job.get("location"), 180)
        description = self._plain_text(job.get("description"), 12000)
        correction_block = (
            f"\nCORRECTION REQUIRED FOR THE GAP PLAN ONLY:\n{correction}\n"
            if correction
            else ""
        )

        return f"""
You are the GAP EDITOR for a job-tailored CV.

DO NOT REWRITE THE CV FROM SCRATCH. Treat the LOCKED BASELINE CV as an
immutable structural and editorial baseline. Your task is limited to identifying
small, source-backed clauses that can be appended to exact existing bullets.

BEFORE EDITING
1. Extract and prioritize the 8-12 most important requirements from the JOB.
2. Map each requirement to direct evidence from the MASTER CAREER DOCUMENT,
   BASE CV, or LOCKED BASELINE CV.
3. Identify the exact existing bullet where genuinely missing evidence belongs.
4. Leave the bullet unchanged when no meaningful job-specific evidence applies.

FOR EACH PRIORITIZED REQUIREMENT
1. Mark already_covered when the locked CV already states adequate evidence.
2. Mark add_supported_evidence only when the locked CV is missing useful evidence
   that is explicitly present in one of the candidate sources.
3. Mark unsupported when neither source proves it.
4. For add_supported_evidence, identify one exact existing company and one exact
   existing workstream label before the colon. Write one concise addition that
   strengthens that bullet without replacing or weakening its current text.
5. Copy at least one exact excerpt from the master document, base CV, or locked
   baseline into source_evidence. Do not paraphrase source_evidence; Python
   verifies that it occurs in one of those candidate sources.
6. proposed additions must be factual, sharp, and at most 180 characters. Prefer
   job-relevant ownership, system scope, evaluation, deployment, monitoring, or
   meaningful impact. Omit incidental sample counts, window durations, long model
   lists, and low-level implementation details unless they prove material scale,
   a required skill, or a strong outcome. Never repeat the job wording as proof.
7. Add a skill only when its exact name is present in the source documents.
8. Never invent, infer, or upgrade an ownership claim. Do not use verification
   items, future ideas, or interview reconstruction notes as past experience.
9. Do not suggest removing, renaming, merging, reordering, or rewriting anything
   in the locked CV. Existing content is immutable.
10. Use ASCII hyphens and preserve "approximately" for approximate source facts.
11. Preserve every section title, company, project, paper, date, professional
    title, measurable result, domain term, and the recognizable wording of each bullet.
12. Modify no more than 5-15% of the CV. Prefer one precise appended clause over
    replacing a bullet. Never make the result emptier than the baseline.
13. Use job terminology naturally and only when evidence supports it. Do not
    keyword-stuff or replace clear domain language with abstract corporate language.
14. When relevant and known, name the evaluated models and the selected final
    model. Treat benchmarking as supporting evidence and end with the selected
    solution, production result, or measured outcome.
15. Keep the layout, one-page density, and typography unchanged. If an addition
    is too long, shorten that addition; never delete experience or request a smaller font.

Python will produce a pre-PDF change log for every accepted edit containing the
original text, proposed text, job requirement addressed, and exact evidence source.
Python also rejects changes above the 15% budget or any result that changes baseline text.

Important examples of valid evidence mapping:
- Real-time is proven by Wonderful streaming audio and its temporal decision
  layer, plus Gracefall and Shekel live systems.
- End-to-end ownership is proven across Wonderful, Gracefall, Shekel error
  detection, and Shekel automatic weight learning.
- Feature engineering and exploration are strongly proven at Shekel and Gracefall.
- scikit-learn/XGBoost-family requirements map to explicit Random Forest, XGBoost,
  SVM, Logistic Regression, DBSCAN, Grid Search, cross-validation, and threshold work.
- Time-series maps to Gracefall EEG, Shekel shelf sensors, and Mprest power data.

FIT ANALYSIS
Score against the actual job. A hard gap requires an explicit contradiction;
source silence is a fixable or unsupported gap, not a contradiction.

JOB
Title: {title or "Unknown"}
Company: {company or "Unknown"}
Location: {location or "Unknown"}
Description:
{description or "No description was captured. Tailor conservatively to the job title only."}

Return ONLY valid JSON with this exact shape:
{{
  "fit_analysis": {{
    "fit_score": 0-10,
    "verdict": "strong_match | good_match | stretch | poor_match",
    "rationale": "concise evidence-based assessment",
    "matching_strengths": ["specific source-backed matches"],
    "fixable_gaps": ["missing or weak but learnable items"],
    "hard_gaps": ["explicit non-negotiable contradictions only"]
  }},
  "requirements": [
    {{
      "requirement": "one responsibility or qualification from the job",
      "category": "responsibility | qualification",
      "status": "already_covered | add_supported_evidence | unsupported",
      "source_evidence": ["exact excerpt from a source"],
      "target_company": "exact locked-CV company or empty string",
      "target_workstream": "exact locked-CV bullet label or empty string",
      "addition": "concise source-supported sentence to append or empty string",
      "skill_additions": ["exact source-supported skills missing from locked CV"]
    }}
  ]
}}

{correction_block}

LOCKED BASELINE CV - DO NOT REWRITE OR DELETE
----------------------------------------------
{json.dumps(self.baseline_payload, ensure_ascii=False, indent=2)}

MASTER CAREER DOCUMENT
----------------------
{self.career_text}

BASE CV
-------
{self.base_cv_text or "Not provided."}
""".strip()

    def _call_structured_model(
        self,
        prompt: str,
        *,
        schema_name: str,
        schema: dict[str, Any],
        max_output_tokens: int,
    ) -> dict[str, Any]:
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise TailoredCVError(
                "The 'openai' package is required for CV tailoring"
            ) from exc

        api_key = self._load_openai_api_key(self.api_key_path)
        try:
            client = OpenAI(api_key=api_key)
            response = client.responses.create(
                model=self.model_name,
                reasoning={"effort": self.reasoning_effort},
                input=[{"role": "user", "content": prompt}],
                text={
                    "format": {
                        "type": "json_schema",
                        "name": schema_name,
                        "schema": schema,
                        "strict": True,
                    },
                    "verbosity": "low",
                },
                max_output_tokens=max_output_tokens,
                store=False,
            )
            content = response.output_text
        except Exception as exc:
            safe_error = str(exc).replace(api_key, "[REDACTED]")
            raise TailoredCVError(
                f"OpenAI CV tailoring with '{self.model_name}' failed: {safe_error}"
            ) from exc
        return self._extract_json(content)

    def _call_model(self, prompt: str) -> dict[str, Any]:
        return self._call_structured_model(
            prompt,
            schema_name="cv_gap_analysis",
            schema=self.GAP_ANALYSIS_SCHEMA,
            max_output_tokens=10000,
        )

    def _validator_prompt(
        self,
        job: dict[str, Any],
        fit_analysis: dict[str, Any],
        payload: dict[str, Any],
        gap_plan: dict[str, Any] | None = None,
        change_log: list[dict[str, Any]] | None = None,
    ) -> str:
        return f"""
You are the independent validator for an ADDITIVE CV gap plan. Review only
whether the proposed additions correctly connect missing job requirements to
verified candidate evidence. Do not request unrelated CV rewrites.

APPROVE only when quality_score is 9 or 10 and every condition is satisfied:
1. Every distinct responsibility and qualification in the job was assessed.
2. Each addition addresses a real coverage gap; reject duplicate or irrelevant text.
3. Every addition is fully supported by its cited evidence and the master document.
4. No requirement became a candidate claim without source evidence.
5. No baseline content, metric, workstream, project, or publication changed.
6. Added wording is sharp and concise: concrete data, action, method, ownership,
   evaluation, deployment, monitoring, or outcome.
7. Reject vague phrases including "worked across", "made scalable", "strong
   metrics", "helped", "supported", and "worked on".
8. Targets use exact existing company and workstream names.
9. Reject incidental sample counts, window durations, or long model inventories
   unless they materially prove scale, a required skill, or a strong outcome.
10. Reject any proposed change that is less clear than the original, removes a
    result, exaggerates experience, changes the nature of a project, replaces
    domain language with abstractions, or ends on benchmarking without the
    selected solution or result when that outcome is known.
11. Require 8-12 prioritized requirements, a complete change log, no more than
    15% modification, and unchanged one-page typography.

Return precise, actionable issues about the gap plan only. Do not rewrite the CV.

JOB
{json.dumps(job, ensure_ascii=False, indent=2)}

LOCKED BASELINE CV
{json.dumps(self.baseline_payload, ensure_ascii=False, indent=2)}

CANDIDATE FIT ANALYSIS
{json.dumps(fit_analysis, ensure_ascii=False, indent=2)}

GAP PLAN
{json.dumps(gap_plan or {}, ensure_ascii=False, indent=2)}

PRE-PDF CHANGE LOG
{json.dumps(change_log or [], ensure_ascii=False, indent=2)}

ADDITIVE RESULT
{json.dumps(payload, ensure_ascii=False, indent=2)}

MASTER CAREER DOCUMENT
{self.career_text}

BASE CV
{self.base_cv_text or "Not provided."}
""".strip()

    def _call_validator_model(
        self,
        job: dict[str, Any],
        fit_analysis: dict[str, Any],
        payload: dict[str, Any],
        gap_plan: dict[str, Any] | None = None,
        change_log: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        last_error: TailoredCVError | None = None
        raw: dict[str, Any] | None = None
        for _attempt in range(2):
            try:
                raw = self._call_structured_model(
                    self._validator_prompt(
                        job,
                        fit_analysis,
                        payload,
                        gap_plan=gap_plan,
                        change_log=change_log,
                    ),
                    schema_name="cv_validation",
                    schema=self.VALIDATOR_SCHEMA,
                    max_output_tokens=6000,
                )
                break
            except TailoredCVError as exc:
                last_error = exc
        if raw is None:
            raise last_error or TailoredCVError(
                "Independent validator returned no structured result"
            )
        try:
            score = int(raw.get("quality_score"))
        except (TypeError, ValueError) as exc:
            raise TailoredCVError("CV validator returned an invalid score") from exc
        issues = raw.get("issues") if isinstance(raw.get("issues"), list) else []
        missing = (
            raw.get("missing_or_weakened_claims")
            if isinstance(raw.get("missing_or_weakened_claims"), list)
            else []
        )
        unsupported = (
            raw.get("unsupported_claims")
            if isinstance(raw.get("unsupported_claims"), list)
            else []
        )
        vague = (
            raw.get("vague_phrases")
            if isinstance(raw.get("vague_phrases"), list)
            else []
        )
        approved = bool(raw.get("approved")) and score >= 9
        if issues or missing or unsupported or vague:
            approved = False
        return {
            "approved": approved,
            "quality_score": max(0, min(10, score)),
            "issues": issues,
            "missing_or_weakened_claims": missing,
            "unsupported_claims": unsupported,
            "vague_phrases": vague,
        }

    @staticmethod
    def _validator_feedback(validation: dict[str, Any]) -> str:
        lines = [
            f"Independent validator score: {validation['quality_score']}/10.",
            "Fix every item below without deleting or weakening protected claims:",
        ]
        for issue in validation["issues"]:
            lines.append(
                f"- {issue.get('field', 'CV')}: {issue.get('problem', '')} "
                f"Required fix: {issue.get('required_fix', '')}"
            )
        for claim in validation["missing_or_weakened_claims"]:
            lines.append(f"- Restore protected claim: {claim}")
        for claim in validation["unsupported_claims"]:
            lines.append(f"- Remove or source unsupported claim: {claim}")
        for phrase in validation["vague_phrases"]:
            lines.append(f"- Replace vague wording with concrete evidence: {phrase}")
        return "\n".join(lines)

    def _clean_fit_analysis(self, raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise TailoredCVError("OpenAI response is missing fit analysis")
        try:
            score = int(raw.get("fit_score"))
        except (TypeError, ValueError) as exc:
            raise TailoredCVError("Fit analysis has an invalid score") from exc
        if not 0 <= score <= 10:
            raise TailoredCVError("Fit score must be between 0 and 10")

        verdict = self._plain_text(raw.get("verdict"), 40).lower()
        if verdict not in {"strong_match", "good_match", "stretch", "poor_match"}:
            raise TailoredCVError(f"Invalid fit verdict: {verdict or 'empty'}")

        def clean_list(name: str, limit: int = 8) -> list[str]:
            values: list[str] = []
            for item in raw.get(name) or []:
                text = self._plain_text(item, 260)
                if text:
                    values.append(text)
                if len(values) >= limit:
                    break
            return values

        rationale = self._plain_text(raw.get("rationale"), 900)
        if not rationale:
            raise TailoredCVError("Fit analysis is missing its rationale")
        return {
            "fit_score": score,
            "verdict": verdict,
            "rationale": rationale,
            "matching_strengths": clean_list("matching_strengths"),
            "fixable_gaps": clean_list("fixable_gaps"),
            "hard_gaps": clean_list("hard_gaps"),
        }

    @classmethod
    def _normalized_evidence(cls, value: Any) -> str:
        return cls._plain_text(value, 100000).casefold()

    def _find_baseline_target(
        self, company: str, workstream: str
    ) -> tuple[int, int] | None:
        for role_index, role in enumerate(self.baseline_payload["experience"]):
            if role["company"] != company:
                continue
            for bullet_index, bullet in enumerate(role["bullets"]):
                if self._bullet_name(bullet) == workstream:
                    return role_index, bullet_index
        return None

    def _clean_gap_plan(self, raw: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise TailoredCVError("Gap editor response must be a JSON object")
        fit_analysis = self._clean_fit_analysis(raw.get("fit_analysis"))
        requirements_raw = raw.get("requirements")
        if not isinstance(requirements_raw, list) or not requirements_raw:
            raise TailoredCVError("Gap editor did not assess any job requirements")
        if not 8 <= len(requirements_raw) <= 12:
            raise TailoredCVError(
                "Gap editor must prioritize 8-12 job requirements; "
                f"received {len(requirements_raw)}"
            )

        source_text = self._normalized_evidence(
            f"{self.career_text}\n{self.base_cv_text}\n"
            f"{json.dumps(self.baseline_payload, ensure_ascii=False)}"
        )
        cleaned_requirements: list[dict[str, Any]] = []
        seen_requirements: set[str] = set()
        for item in requirements_raw:
            if not isinstance(item, dict):
                raise TailoredCVError("Gap editor returned an invalid requirement")
            requirement = self._plain_text(item.get("requirement"), 500)
            category = self._plain_text(item.get("category"), 30)
            status = self._plain_text(item.get("status"), 40)
            if not requirement:
                raise TailoredCVError("Gap editor returned an empty requirement")
            key = requirement.casefold()
            if key in seen_requirements:
                raise TailoredCVError(
                    f"Gap editor assessed a requirement twice: {requirement}"
                )
            seen_requirements.add(key)
            if category not in {"responsibility", "qualification"}:
                raise TailoredCVError(
                    f"Invalid requirement category: {category or 'empty'}"
                )
            if status not in {
                "already_covered",
                "add_supported_evidence",
                "unsupported",
            }:
                raise TailoredCVError(
                    f"Invalid requirement status: {status or 'empty'}"
                )

            evidence = [
                self._plain_text(value, 700)
                for value in (item.get("source_evidence") or [])
                if self._plain_text(value, 700)
            ]
            for quote in evidence:
                if self._normalized_evidence(quote) not in source_text:
                    raise TailoredCVError(
                        "Source evidence is not an exact excerpt from the master "
                        "document, base CV, or locked baseline: "
                        + quote[:120]
                    )

            company = self._plain_text(item.get("target_company"), 100)
            workstream = self._plain_text(item.get("target_workstream"), 120)
            addition = self._plain_text(item.get("addition"), 300)
            skills = [
                self._plain_text(value, 80)
                for value in (item.get("skill_additions") or [])
                if self._plain_text(value, 80)
            ]

            if status == "add_supported_evidence":
                if not evidence:
                    raise TailoredCVError(
                        f"Missing source evidence for addition: {requirement}"
                    )
                if not company or not workstream or not addition:
                    raise TailoredCVError(
                        f"Addition is missing an exact target or text: {requirement}"
                    )
                if self._find_baseline_target(company, workstream) is None:
                    raise TailoredCVError(
                        "Addition target is not an exact baseline workstream: "
                        f"{company} / {workstream}"
                    )
                if len(addition) > 180:
                    raise TailoredCVError(
                        f"Proposed addition exceeds 180 characters: {addition[:90]}"
                    )
                self._validate_sharp_text(addition)
                unsupported_numbers = (
                    self._number_tokens(addition) - self._source_numbers
                )
                if unsupported_numbers:
                    raise TailoredCVError(
                        "Unsupported numeric claim in addition: "
                        + ", ".join(sorted(unsupported_numbers))
                    )
                for skill in skills:
                    if skill.casefold() not in source_text:
                        raise TailoredCVError(
                            f"Skill addition is not explicitly present in sources: {skill}"
                        )
            elif addition or company or workstream or skills:
                raise TailoredCVError(
                    f"{status} requirement must not contain an edit: {requirement}"
                )

            cleaned_requirements.append(
                {
                    "requirement": requirement,
                    "category": category,
                    "status": status,
                    "source_evidence": evidence,
                    "target_company": company,
                    "target_workstream": workstream,
                    "addition": addition,
                    "skill_additions": skills,
                }
            )

        return {
            "fit_analysis": fit_analysis,
            "requirements": cleaned_requirements,
        }

    def _apply_gap_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        payload = copy.deepcopy(self.baseline_payload)
        for requirement in plan["requirements"]:
            if requirement["status"] != "add_supported_evidence":
                continue
            target = self._find_baseline_target(
                requirement["target_company"],
                requirement["target_workstream"],
            )
            if target is None:  # Defensive; _clean_gap_plan already rejects this.
                raise TailoredCVError("Validated addition target disappeared")
            role_index, bullet_index = target
            addition = requirement["addition"].rstrip(".") + "."
            bullet = payload["experience"][role_index]["bullets"][bullet_index]
            if addition.casefold() not in bullet.casefold():
                payload["experience"][role_index]["bullets"][bullet_index] = (
                    bullet.rstrip() + " " + addition
                )
            existing_skills = {
                skill.casefold() for skill in payload["skills"]
            }
            for skill in requirement["skill_additions"]:
                if skill.casefold() not in existing_skills:
                    payload["skills"].append(skill)
                    existing_skills.add(skill.casefold())

        self._validate_additive_result(payload)
        self._validate_change_budget(payload)
        return payload

    @staticmethod
    def _visible_cv_text(payload: dict[str, Any]) -> str:
        values: list[str] = [
            str(payload.get("headline") or ""),
            str(payload.get("professional_summary") or ""),
            *[str(skill) for skill in payload.get("skills") or []],
            str(payload.get("publication") or ""),
        ]
        for role in payload.get("experience") or []:
            values.extend(
                str(role.get(field) or "")
                for field in ("company", "title", "dates", "location")
            )
            values.extend(str(item) for item in role.get("bullets") or [])
        for project in payload.get("projects") or []:
            values.extend(
                str(project.get(field) or "")
                for field in ("name", "description")
            )
        for education in payload.get("education") or []:
            values.extend(
                str(education.get(field) or "")
                for field in ("credential", "institution", "year")
            )
        return "\n".join(value for value in values if value)

    def _change_budget(self, payload: dict[str, Any]) -> dict[str, Any]:
        changed_bullets = 0
        total_bullets = 0
        added_characters = 0
        for base_role, result_role in zip(
            self.baseline_payload["experience"], payload["experience"]
        ):
            for base_bullet, result_bullet in zip(
                base_role["bullets"], result_role["bullets"]
            ):
                total_bullets += 1
                if result_bullet != base_bullet:
                    changed_bullets += 1
                    added_characters += max(
                        0, len(result_bullet) - len(base_bullet)
                    )

        base_skills = self.baseline_payload["skills"]
        result_skills = payload["skills"]
        for skill in result_skills[len(base_skills) :]:
            added_characters += len(skill) + 1

        baseline_characters = len(
            self._visible_cv_text(self.baseline_payload)
        )
        changed_bullet_percentage = (
            (changed_bullets / total_bullets) * 100 if total_bullets else 0.0
        )
        added_character_percentage = (
            (added_characters / baseline_characters) * 100
            if baseline_characters
            else 0.0
        )
        return {
            "changed_bullets": changed_bullets,
            "total_bullets": total_bullets,
            "changed_bullet_percentage": round(
                changed_bullet_percentage, 2
            ),
            "added_characters": added_characters,
            "baseline_characters": baseline_characters,
            "added_character_percentage": round(
                added_character_percentage, 2
            ),
        }

    def _validate_change_budget(self, payload: dict[str, Any]):
        budget = self._change_budget(payload)
        maximum_changed_bullets = max(
            1, int(budget["total_bullets"] * 0.15)
        )
        if budget["changed_bullets"] > maximum_changed_bullets:
            raise TailoredCVError(
                "Tailoring changed too many bullets: "
                f"{budget['changed_bullets']} of {budget['total_bullets']} "
                f"(maximum {maximum_changed_bullets})"
            )
        if budget["added_character_percentage"] > 15.0:
            raise TailoredCVError(
                "Tailoring exceeded the 15% CV text-change budget: "
                f"{budget['added_character_percentage']}%"
            )

    def _build_change_log(
        self, plan: dict[str, Any], payload: dict[str, Any]
    ) -> list[dict[str, Any]]:
        change_log: list[dict[str, Any]] = []
        for requirement in plan["requirements"]:
            if requirement["status"] != "add_supported_evidence":
                continue
            target = self._find_baseline_target(
                requirement["target_company"],
                requirement["target_workstream"],
            )
            if target is None:
                raise TailoredCVError("Change-log target is missing")
            role_index, bullet_index = target
            change_log.append(
                {
                    "original_text": self.baseline_payload["experience"][
                        role_index
                    ]["bullets"][bullet_index],
                    "proposed_text": payload["experience"][role_index][
                        "bullets"
                    ][bullet_index],
                    "job_requirement_addressed": requirement["requirement"],
                    "evidence_source": requirement["source_evidence"],
                }
            )
        return change_log

    def _validate_additive_result(self, payload: dict[str, Any]):
        baseline = self.baseline_payload
        immutable_fields = (
            "headline",
            "professional_summary",
            "projects",
            "education",
            "publication",
        )
        for field in immutable_fields:
            if payload.get(field) != baseline.get(field):
                raise TailoredCVError(
                    f"Additive tailoring changed locked field: {field}"
                )
        if payload.get("skills", [])[: len(baseline["skills"])] != baseline["skills"]:
            raise TailoredCVError("Additive tailoring removed or reordered locked skills")
        if len(payload.get("experience", [])) != len(baseline["experience"]):
            raise TailoredCVError("Additive tailoring changed work chronology")
        for base_role, result_role in zip(
            baseline["experience"], payload["experience"]
        ):
            for field in ("company", "title", "dates", "location"):
                if result_role.get(field) != base_role.get(field):
                    raise TailoredCVError(
                        f"Additive tailoring changed locked role field: {field}"
                    )
            if len(result_role.get("bullets", [])) != len(base_role["bullets"]):
                raise TailoredCVError("Additive tailoring removed or added workstreams")
            for base_bullet, result_bullet in zip(
                base_role["bullets"], result_role["bullets"]
            ):
                if not result_bullet.startswith(base_bullet):
                    raise TailoredCVError(
                        "Additive tailoring rewrote or removed baseline bullet: "
                        + self._bullet_name(base_bullet)
                    )
        generated_numbers = self._number_tokens(
            json.dumps(payload, ensure_ascii=False)
        )
        unsupported = sorted(generated_numbers - self._source_numbers)
        if unsupported:
            raise TailoredCVError(
                "Unsupported numeric claims in additive result: "
                + ", ".join(unsupported)
            )
        self._validate_canonical_content(payload)
        self._validate_sharp_wording(payload)

    def _clean_payload(self, raw: dict[str, Any]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "headline": self._plain_text(raw.get("headline"), 120),
            "professional_summary": self._plain_text(
                raw.get("professional_summary"), 650
            ),
            "skills": [],
            "experience": [],
            "projects": [],
            "education": [],
            "publication": self._plain_text(raw.get("publication"), 300),
        }

        seen_skills: set[str] = set()
        for value in raw.get("skills") or []:
            skill = self._plain_text(value, 80)
            key = skill.casefold()
            if skill and key not in seen_skills:
                payload["skills"].append(skill)
                seen_skills.add(key)
            if len(payload["skills"]) >= 24:
                break

        for item in raw.get("experience") or []:
            if not isinstance(item, dict):
                continue
            cleaned = {
                "company": self._plain_text(item.get("company"), 100),
                "title": self._plain_text(item.get("title"), 120),
                "dates": self._plain_text(item.get("dates"), 80),
                "location": self._plain_text(item.get("location"), 80),
                "bullets": [],
            }
            for bullet in item.get("bullets") or []:
                bullet_text = self._plain_text(bullet, 500)
                if bullet_text:
                    if len(bullet_text) > 460:
                        raise TailoredCVError(
                            "Experience bullet exceeds 460 characters: "
                            + bullet_text[:80]
                        )
                    cleaned["bullets"].append(bullet_text)
                if len(cleaned["bullets"]) >= 6:
                    break
            if cleaned["company"] and cleaned["title"] and cleaned["bullets"]:
                payload["experience"].append(cleaned)
            if len(payload["experience"]) >= 7:
                break

        for item in raw.get("projects") or []:
            if not isinstance(item, dict):
                continue
            name = self._plain_text(item.get("name"), 100)
            description = self._plain_text(item.get("description"), 260)
            if name and description:
                payload["projects"].append(
                    {"name": name, "description": description}
                )
            if len(payload["projects"]) >= 10:
                break

        for item in raw.get("education") or []:
            if not isinstance(item, dict):
                continue
            credential = self._plain_text(item.get("credential"), 140)
            institution = self._plain_text(item.get("institution"), 140)
            year = self._plain_text(item.get("year"), 30)
            if credential and institution:
                payload["education"].append(
                    {
                        "credential": credential,
                        "institution": institution,
                        "year": year,
                    }
                )
            if len(payload["education"]) >= 4:
                break

        if not payload["headline"]:
            payload["headline"] = "Data Scientist | Algorithm Developer"
        if not payload["professional_summary"]:
            raise TailoredCVError("Tailored CV is missing a professional summary")
        if not payload["experience"]:
            raise TailoredCVError("Tailored CV is missing work experience")
        if (
            self.required_publication_title
            and self.required_publication_title.casefold()
            not in payload["publication"].casefold()
        ):
            raise TailoredCVError(
                "Required research paper is missing or incomplete: "
                + self.required_publication_title
            )

        self._validate_canonical_content(payload)
        self._validate_sharp_wording(payload)

        generated_numbers = self._number_tokens(
            json.dumps(payload, ensure_ascii=False)
        )
        unsupported = sorted(generated_numbers - self._source_numbers)
        if unsupported:
            raise TailoredCVError(
                "Unsupported numeric claims in model output: " + ", ".join(unsupported)
            )
        return payload

    @staticmethod
    def _bullet_name(bullet: str) -> str:
        if ":" not in bullet:
            return ""
        return bullet.split(":", 1)[0].strip()

    def _validate_canonical_content(self, payload: dict[str, Any]):
        """Reject renamed, merged, or omitted source-locked workstreams."""
        errors: list[str] = []
        for employer_key, required_names in self.canonical_workstreams.items():
            matching_role = next(
                (
                    role
                    for role in payload["experience"]
                    if employer_key in role["company"].casefold()
                ),
                None,
            )
            if matching_role is None:
                errors.append(f"missing employer chronology: {employer_key}")
                continue

            actual_names = [
                self._bullet_name(bullet) for bullet in matching_role["bullets"]
            ]
            missing_names = [
                name for name in required_names if name not in actual_names
            ]
            unapproved_names = [
                name
                for name in actual_names
                if not name or name not in required_names
            ]
            duplicate_names = sorted(
                {name for name in actual_names if actual_names.count(name) > 1}
            )
            if missing_names:
                errors.append(
                    f"{employer_key} missing canonical workstreams: "
                    + ", ".join(missing_names)
                )
            if unapproved_names:
                errors.append(
                    f"{employer_key} used unclear/unapproved labels: "
                    + ", ".join(name or "<missing label>" for name in unapproved_names)
                )
            if duplicate_names:
                errors.append(
                    f"{employer_key} repeated workstreams: "
                    + ", ".join(duplicate_names)
                )

        if self.canonical_projects:
            approved_projects = set(self.canonical_projects)
            actual_projects = {
                project["name"] for project in payload["projects"]
            }
            unapproved_projects = [
                project["name"]
                for project in payload["projects"]
                if project["name"] not in approved_projects
            ]
            if unapproved_projects:
                errors.append(
                    "unclear/unapproved selected-project names: "
                    + ", ".join(unapproved_projects)
                )
        if self.preserved_projects:
            actual_projects = {
                project["name"] for project in payload["projects"]
            }
            required_projects = {
                project["name"] for project in self.preserved_projects
            }
            missing_projects = sorted(required_projects - actual_projects)
            if missing_projects:
                errors.append(
                    "missing protected projects: " + ", ".join(missing_projects)
                )

        if errors:
            raise TailoredCVError("Canonical content validation failed: " + "; ".join(errors))

    def _validate_sharp_text(self, text: str):
        banned = (
            "worked across",
            "worked on",
            "made scalable",
            "strong accuracy metrics",
            "helped ",
            "supported ",
            "various ",
        )
        violations = sorted(
            phrase.strip()
            for phrase in banned
            if phrase in text.casefold()
        )
        if violations:
            raise TailoredCVError(
                "Vague CV wording is not allowed: " + ", ".join(violations)
            )

    def _validate_sharp_wording(self, payload: dict[str, Any]):
        text_fields = [payload["professional_summary"]]
        text_fields.extend(
            bullet
            for role in payload["experience"]
            for bullet in role["bullets"]
        )
        text_fields.extend(
            project["description"] for project in payload["projects"]
        )
        for text in text_fields:
            self._validate_sharp_text(text)

    @staticmethod
    def _slug(value: Any, fallback: str, max_length: int = 45) -> str:
        text = str(value or "").strip().lower()
        text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
        return (text[:max_length].rstrip("-") or fallback)

    def _cache_job_description(self, job: dict[str, Any]) -> Path | None:
        description = self._plain_text(job.get("description"), 50000)
        if not description:
            return None
        self.job_cache_dir.mkdir(parents=True, exist_ok=True)
        cache_path = self.job_cache_dir / (
            self._slug(job.get("id"), "job", 50) + ".json"
        )
        cached_job = {
            "id": job.get("id"),
            "title": job.get("title"),
            "company": job.get("company"),
            "location": job.get("location"),
            "link": job.get("link"),
            "description": description,
            "cached_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        try:
            cache_path.write_text(
                json.dumps(cached_job, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            raise TailoredCVError(
                f"Could not cache job description: {exc}"
            ) from exc
        return cache_path

    def _contact_line(self) -> str:
        values: list[str] = []
        email = self._plain_text(self.personal_info.get("email"), 120)
        phone = self._plain_text(self.personal_info.get("phone"), 80)
        linkedin = self._plain_text(self.personal_info.get("linkedin_url"), 180)
        github = self._plain_text(self.personal_info.get("github_url"), 180)
        website = self._plain_text(self.personal_info.get("website"), 180)

        if phone:
            values.append(phone)
        if email:
            values.append(email)
        if linkedin:
            values.append(linkedin.removeprefix("https://").removeprefix("http://").rstrip("/"))
        if github:
            values.append(github.removeprefix("https://").removeprefix("http://").rstrip("/"))
        if website:
            values.append(website.removeprefix("https://").removeprefix("http://").rstrip("/"))
        return "  |  ".join(values)

    def _styles(self, compact: bool) -> dict[str, ParagraphStyle]:
        """Styles matching the supplied Hello Heart CV template."""
        base = getSampleStyleSheet()
        # Keep the main column typographically steady. Compact mode scales the
        # whole hierarchy uniformly instead of shrinking individual sections.
        scale = 0.95 if compact else 1.0
        return {
            "summary": ParagraphStyle(
                "CVSummary",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=9.2 * scale,
                leading=10.8 * scale,
                textColor=BODY_INK,
                spaceAfter=0,
            ),
            "section": ParagraphStyle(
                "CVSection",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=13.0 * scale,
                leading=14.0 * scale,
                textColor=SIDEBAR_NAVY,
                spaceBefore=0.8 * mm * scale,
                spaceAfter=0.15 * mm * scale,
                keepWithNext=True,
            ),
            "education": ParagraphStyle(
                "CVEducation",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=8.9 * scale,
                leading=10.2 * scale,
                leftIndent=11.5 * mm,
                firstLineIndent=0,
                bulletIndent=6.4 * mm,
                textColor=BODY_INK,
                spaceAfter=0.1 * mm,
            ),
            "role": ParagraphStyle(
                "CVRole",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=9.1 * scale,
                leading=10.3 * scale,
                textColor=SIDEBAR_NAVY,
                spaceBefore=0.45 * mm * scale,
                spaceAfter=0.1 * mm,
                keepWithNext=True,
            ),
            "bullet": ParagraphStyle(
                "CVBullet",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=8.9 * scale,
                leading=10.2 * scale,
                leftIndent=11.5 * mm,
                firstLineIndent=0,
                bulletIndent=6.4 * mm,
                textColor=BODY_INK,
                spaceAfter=0.1 * mm,
            ),
            "project": ParagraphStyle(
                "CVProject",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=8.9 * scale,
                leading=10.2 * scale,
                leftIndent=11.5 * mm,
                firstLineIndent=0,
                bulletIndent=6.4 * mm,
                textColor=BODY_INK,
                spaceAfter=0.1 * mm,
            ),
            "sidebar_name": ParagraphStyle(
                "SidebarName",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=17.5,
                leading=19,
                textColor=colors.white,
                alignment=TA_CENTER,
            ),
            "sidebar_title": ParagraphStyle(
                "SidebarTitle",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=13.0,
                leading=14.5,
                textColor=SIDEBAR_TEXT,
                alignment=TA_CENTER,
            ),
            "sidebar_section": ParagraphStyle(
                "SidebarSection",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=11.5,
                leading=13,
                textColor=SIDEBAR_TEXT,
                spaceAfter=1.8 * mm,
            ),
            "sidebar_contact": ParagraphStyle(
                "SidebarContact",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=10.8,
                leading=14.4,
                textColor=SIDEBAR_TEXT,
                alignment=TA_CENTER,
            ),
            "sidebar_group": ParagraphStyle(
                "SidebarGroup",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=9.25,
                leading=10.5,
                textColor=colors.white,
                spaceAfter=0.3 * mm,
            ),
            "sidebar_value": ParagraphStyle(
                "SidebarValue",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=9.2,
                leading=10.8,
                textColor=colors.white,
                spaceAfter=3.7 * mm,
            ),
            "sidebar_language": ParagraphStyle(
                "SidebarLanguage",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=10.8,
                leading=14.4,
                textColor=colors.white,
                spaceAfter=2.8 * mm,
            ),
        }

    @staticmethod
    def _safe(value: Any) -> str:
        return html.escape(str(value or ""), quote=False)

    @staticmethod
    def _group_sidebar_skills(skills: list[str]) -> list[tuple[str, list[str]]]:
        groups = {
            "Programming": [],
            "Machine Learning & Statistics": [],
            "Time Series": [],
            "Production ML": [],
            "GenAI": [],
        }
        for skill in skills:
            normalized = skill.lower()
            if any(term in normalized for term in ("python", "sql", "java", "go")):
                group = "Programming"
            elif any(
                term in normalized
                for term in (
                    "time-series",
                    "time series",
                    "forecast",
                    "signal processing",
                    "system identification",
                )
            ):
                group = "Time Series"
            elif any(
                term in normalized
                for term in (
                    "aws",
                    "gcp",
                    "cloud",
                    "docker",
                    "kubernetes",
                    "deploy",
                    "monitor",
                    "version",
                    "production",
                )
            ):
                group = "Production ML"
            elif any(
                term in normalized
                for term in ("llm", "rag", "agent", "retrieval", "generative")
            ):
                group = "GenAI"
            else:
                group = "Machine Learning & Statistics"
            if skill not in groups[group]:
                groups[group].append(skill)
        return [(name, values) for name, values in groups.items() if values]

    @staticmethod
    def _bullet_label(bullet: str) -> str:
        if ":" in bullet:
            label, remainder = bullet.split(":", 1)
            if 2 <= len(label.split()) <= 8:
                return (
                    f"<b>{html.escape(label)}:</b> "
                    f"{html.escape(remainder.strip())}"
                )
        lowered = bullet.lower()
        patterns = [
            (("f5-tts", "hebrew speech"), "Hebrew TTS"),
            (("gender classification",), "Gender Classification Model"),
            (("rag", "retrieval"), "Scalable RAG System"),
            (("end-of-turn",), "Multimodal End-of-Turn Prediction"),
            (("multi-agent",), "Multi-Agent System"),
            (("fall", "eeg"), "Real-Time Fall Detection"),
            (("dbscan", "product weight"), "Unsupervised Product Weight Learning"),
            (("recognition-error", "error classifier"), "Real-Time Error Detection"),
            (("shelf recognition", "weight-sensor"), "Product Recognition Algorithm"),
            (("cnn-lstm", "power forecasting"), "Time-Series Forecasting"),
            (("peak-shaving",), "Peak Shaving Algorithm"),
            (("survival",), "Survival Analysis Algorithm"),
            (("green-energy",), "Optimization & Graph Algorithms"),
        ]
        for terms, label in patterns:
            if any(term in lowered for term in terms):
                return f"<b>{label}:</b> {html.escape(bullet)}"
        return html.escape(bullet)

    def _draw_sidebar(
        self,
        canvas,
        payload: dict[str, Any],
        styles: dict[str, ParagraphStyle],
    ):
        width, height = A4
        sidebar_x = 143 * mm
        sidebar_width = width - sidebar_x
        canvas.saveState()
        canvas.setFillColor(SIDEBAR_NAVY)
        canvas.rect(sidebar_x, 0, sidebar_width, height, stroke=0, fill=1)
        canvas.setFillColor(ACCENT_BLUE)
        canvas.rect(sidebar_x, 0, 1.05 * mm, height, stroke=0, fill=1)

        content_x = sidebar_x + 5.5 * mm
        content_width = sidebar_width - 11 * mm

        def draw_paragraph(markup: str, style: ParagraphStyle, y_top: float):
            paragraph = Paragraph(markup, style)
            _, paragraph_height = paragraph.wrap(content_width, height)
            paragraph.drawOn(
                canvas, content_x, y_top - paragraph_height
            )
            return y_top - paragraph_height

        y = height - 20 * mm
        y = draw_paragraph("ASAEL BAR ILAN", styles["sidebar_name"], y)
        y -= 1.5 * mm
        title = self.personal_info.get(
            "professional_title",
            "Senior Data Scientist, Algorithm Developer",
        )
        y = draw_paragraph(
            self._safe(title).replace(",", ",<br/>", 1),
            styles["sidebar_title"],
            y,
        )
        y -= 6.5 * mm
        canvas.setStrokeColor(colors.white)
        canvas.setLineWidth(0.65)
        canvas.line(sidebar_x, y, width, y)

        y -= 12 * mm
        y = draw_paragraph(
            "PERSONAL DETAILS", styles["sidebar_section"], y
        )
        phone = self._safe(self.personal_info.get("phone", ""))
        email = self._safe(self.personal_info.get("email", ""))
        contact = "<br/>".join(value for value in (phone, email) if value)
        y = draw_paragraph(contact, styles["sidebar_contact"], y)

        y -= 14 * mm
        y = draw_paragraph(
            "TECHNICAL SKILLS", styles["sidebar_section"], y
        )
        for group_name, values in self._group_sidebar_skills(payload["skills"]):
            y = draw_paragraph(
                self._safe(group_name), styles["sidebar_group"], y
            )
            y = draw_paragraph(
                self._safe(", ".join(values[:7])),
                styles["sidebar_value"],
                y,
            )

        languages = self.personal_info.get(
            "languages",
            {"Hebrew": "Native", "English": "High Proficiency"},
        )
        language_top = min(y - 7 * mm, 85 * mm)
        draw_paragraph(
            "<u>LANGUAGES</u>", styles["sidebar_section"], language_top
        )
        language_y = language_top - 14 * mm
        if isinstance(languages, dict):
            for language, proficiency in languages.items():
                language_y = draw_paragraph(
                    f"{self._safe(language)}: {self._safe(proficiency)}",
                    styles["sidebar_language"],
                    language_y,
                )
        canvas.restoreState()

    def _render_once(
        self,
        payload: dict[str, Any],
        output_path: Path,
        *,
        target_role: str,
        compact: bool,
        bullet_limit: int,
        project_limit: int,
    ) -> int:
        styles = self._styles(compact)
        frame = Frame(
            5 * mm,
            5 * mm,
            133 * mm,
            A4[1] - 10 * mm,
            id="main",
            leftPadding=0,
            rightPadding=0,
            topPadding=0,
            bottomPadding=0,
        )
        continuation_frame = Frame(
            12 * mm,
            10 * mm,
            A4[0] - 24 * mm,
            A4[1] - 35 * mm,
            id="continuation",
            leftPadding=0,
            rightPadding=0,
            topPadding=0,
            bottomPadding=0,
        )

        def draw_continuation_header(canvas, _current_doc):
            width, height = A4
            canvas.saveState()
            canvas.setFillColor(SIDEBAR_NAVY)
            canvas.rect(0, height - 20 * mm, width, 20 * mm, stroke=0, fill=1)
            canvas.setFillColor(ACCENT_BLUE)
            canvas.rect(0, height - 20 * mm, width, 1.05 * mm, stroke=0, fill=1)
            canvas.setFillColor(colors.white)
            canvas.setFont("Helvetica-Bold", 14)
            canvas.drawString(12 * mm, height - 12.5 * mm, "ASAEL BAR ILAN")
            canvas.setFont("Helvetica", 9.5)
            canvas.drawRightString(
                width - 12 * mm,
                height - 12.2 * mm,
                self._plain_text(
                    self.personal_info.get(
                        "professional_title",
                        "Senior Data Scientist, Algorithm Developer",
                    ),
                    100,
                ),
            )
            canvas.restoreState()

        doc = BaseDocTemplate(
            str(output_path),
            pagesize=A4,
            leftMargin=5 * mm,
            rightMargin=72 * mm,
            topMargin=5 * mm,
            bottomMargin=5 * mm,
            title=f"Asael Bar Ilan - {target_role}",
            author="Asael Bar Ilan",
            subject="Tailored curriculum vitae",
        )
        doc.addPageTemplates(
            [
                PageTemplate(
                    id="cv",
                    frames=[frame],
                    onPage=lambda canvas, _current_doc: self._draw_sidebar(
                        canvas, payload, styles
                    ),
                    autoNextPageTemplate="continuation",
                ),
                PageTemplate(
                    id="continuation",
                    frames=[continuation_frame],
                    onPage=draw_continuation_header,
                )
            ]
        )

        story: list[Flowable] = []
        summary_box = Table(
            [[Paragraph(
                self._safe(payload["professional_summary"]), styles["summary"]
            )]],
            colWidths=[133 * mm],
        )
        summary_box.setStyle(
            TableStyle(
                [
                    ("LINEBEFORE", (0, 0), (0, 0), 1.5, SIDEBAR_NAVY),
                    ("LEFTPADDING", (0, 0), (0, 0), 2.6 * mm),
                    ("RIGHTPADDING", (0, 0), (0, 0), 0),
                    ("TOPPADDING", (0, 0), (0, 0), 0.4 * mm),
                    ("BOTTOMPADDING", (0, 0), (0, 0), 0.4 * mm),
                ]
            )
        )
        story.append(summary_box)

        def add_section(title: str):
            story.append(Paragraph(title, styles["section"]))
            story.append(
                HRFlowable(
                    width="100%",
                    thickness=0.55,
                    color=SECTION_RULE,
                    spaceBefore=0,
                    spaceAfter=0.4 * mm,
                )
            )

        if payload["education"]:
            add_section("EDUCATION")
            for item in payload["education"]:
                year = f"<b>{self._safe(item['year'])}:</b> " if item.get("year") else ""
                line = (
                    f"<bullet>&bull;</bullet>{year}"
                    f"<b>{self._safe(item['credential'])}</b> - "
                    f"{self._safe(item['institution'])}"
                )
                story.append(Paragraph(line, styles["education"]))

        add_section("WORK EXPERIENCE")
        for role in payload["experience"]:
            if (
                self.max_pages > 1
                and role["company"].casefold() == "mprest"
            ):
                # Keep the foundational mPrest role with the second-page
                # research/projects tail when page 1 is already visually full.
                # If prior content has already flowed to page 2, this is a no-op.
                story.append(CondPageBreak(75 * mm))
            role_heading = (
                f"{self._safe(role['dates'])}: "
                f"{self._safe(role['title'])} - {self._safe(role['company'])}"
            )
            intro = [Paragraph(role_heading, styles["role"])]
            bullets = role["bullets"][:bullet_limit]
            if bullets:
                intro.append(
                    Paragraph(
                        "<bullet>&bull;</bullet>"
                        + self._bullet_label(bullets[0]),
                        styles["bullet"],
                    )
                )
            story.append(KeepTogether(intro))
            for bullet in bullets[1:]:
                story.append(
                    Paragraph(
                        "<bullet>&bull;</bullet>" + self._bullet_label(bullet),
                        styles["bullet"],
                    )
                )

        if payload["publication"]:
            paper_block = [
                Paragraph("RESEARCH PAPER", styles["section"]),
                HRFlowable(
                    width="100%",
                    thickness=0.55,
                    color=SECTION_RULE,
                    spaceBefore=0,
                    spaceAfter=0.4 * mm,
                ),
                Paragraph(
                    "<bullet>&bull;</bullet>"
                    + self._safe(payload["publication"]),
                    styles["project"],
                ),
            ]
            story.append(
                KeepTogether(paper_block)
            )

        projects = payload["projects"][:project_limit]
        if projects:
            add_section("PROJECTS")
            for project in projects:
                line = (
                    f"<bullet>&bull;</bullet><b>{self._safe(project['name'])}:</b> "
                    f"{self._safe(project['description'])}"
                )
                story.append(Paragraph(line, styles["project"]))

        try:
            doc.build(story)
            with output_path.open("rb") as stream:
                return len(_pdf.PdfReader(stream).pages)
        except Exception as exc:
            raise TailoredCVError(f"Could not render tailored CV: {exc}") from exc

    def render_payload(
        self,
        payload: dict[str, Any],
        output_path: str | os.PathLike[str],
        *,
        target_role: str,
    ) -> int:
        """Render a validated payload and enforce the configured page limit."""
        destination = Path(output_path).expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        attempts = [(False, 6, 10)]
        if not self.fixed_typography:
            attempts.append((True, 6, 10))
        best_path: Path | None = None
        best_page_count = self.max_pages + 1
        candidates: list[Path] = []
        for index, (compact, bullet_limit, project_limit) in enumerate(attempts):
            candidate = destination.with_name(
                f".{destination.stem}.layout-{index}{destination.suffix}"
            )
            candidates.append(candidate)
            page_count = self._render_once(
                payload,
                candidate,
                target_role=target_role,
                compact=compact,
                bullet_limit=bullet_limit,
                project_limit=project_limit,
            )
            if page_count <= self.max_pages:
                best_path = candidate
                best_page_count = page_count
                # Preserve the largest readable typography. Later attempts are
                # fallbacks, never an excuse to delete or shrink accepted content.
                break

        if best_path:
            best_path.replace(destination)
            for candidate in candidates:
                if candidate != best_path:
                    try:
                        candidate.unlink()
                    except OSError:
                        pass
            return best_page_count

        for candidate in candidates:
            try:
                candidate.unlink()
            except OSError:
                pass
        raise TailoredCVError(
            f"Tailored CV exceeds the {self.max_pages}-page maximum"
        )

    def _validate_fixed_layout(
        self, payload: dict[str, Any], *, target_role: str
    ):
        if not self.fixed_typography:
            return
        self.output_dir.mkdir(parents=True, exist_ok=True)
        check_path = self.output_dir / ".fixed-typography-layout-check.pdf"
        try:
            page_count = self._render_once(
                payload,
                check_path,
                target_role=target_role,
                compact=False,
                bullet_limit=6,
                project_limit=10,
            )
        finally:
            try:
                check_path.unlink()
            except OSError:
                pass
        if page_count > self.max_pages:
            raise TailoredCVError(
                "Proposed additions do not fit the fixed one-page typography. "
                "Shorten only the additions; do not delete baseline content or "
                "shrink the font."
            )

    def generate_for_job(self, job: dict[str, Any]) -> TailoredCVResult:
        """Map job gaps, add verified evidence, validate, render, and audit."""
        cache_path = self._cache_job_description(job)
        feedback_log: list[str] = []

        def remember_feedback(message: str):
            if message and message not in feedback_log:
                feedback_log.append(message)

        payload: dict[str, Any] | None = None
        fit_analysis: dict[str, Any] | None = None
        final_validation: dict[str, Any] | None = None
        final_gap_plan: dict[str, Any] | None = None
        final_change_log: list[dict[str, Any]] | None = None
        edit_history: list[dict[str, Any]] = []
        for cycle in range(1, self.max_edit_cycles + 1):
            print(
                f"[CV] Gap-analysis cycle {cycle}/{self.max_edit_cycles}",
                flush=True,
            )
            try:
                raw = self._call_model(
                    self._prompt(
                        job,
                        correction="\n\n".join(feedback_log),
                    )
                )
                candidate_plan = self._clean_gap_plan(raw)
                candidate_fit = candidate_plan["fit_analysis"]
                candidate_payload = self._apply_gap_plan(candidate_plan)
                candidate_change_log = self._build_change_log(
                    candidate_plan, candidate_payload
                )
                self._validate_fixed_layout(
                    candidate_payload,
                    target_role=self._plain_text(
                        job.get("title"), 100
                    ),
                )
            except TailoredCVError as exc:
                feedback = "Gap editor or source validation failed: " + str(exc)
                remember_feedback(feedback)
                edit_history.append(
                    {
                        "cycle": cycle,
                        "stage": "programmatic_validation",
                        "approved": False,
                        "feedback": feedback,
                    }
                )
                print(f"[CV] Draft rejected: {feedback}", flush=True)
                continue

            print(f"[CV] Validator cycle {cycle}/{self.max_edit_cycles}", flush=True)
            try:
                validation = self._call_validator_model(
                    job,
                    candidate_fit,
                    candidate_payload,
                    gap_plan=candidate_plan,
                    change_log=candidate_change_log,
                )
            except TailoredCVError as exc:
                feedback = "Independent validator failed: " + str(exc)
                remember_feedback(feedback)
                edit_history.append(
                    {
                        "cycle": cycle,
                        "stage": "independent_validator_error",
                        "approved": False,
                        "feedback": feedback,
                    }
                )
                print(f"[CV] {feedback}", flush=True)
                continue
            edit_history.append(
                {
                    "cycle": cycle,
                    "stage": "independent_validator",
                    **validation,
                }
            )
            if validation["approved"]:
                fit_analysis = candidate_fit
                payload = candidate_payload
                final_validation = validation
                final_gap_plan = candidate_plan
                final_change_log = candidate_change_log
                print(
                    f"[CV] Approved at {validation['quality_score']}/10 "
                    f"on cycle {cycle}",
                    flush=True,
                )
                break
            feedback = self._validator_feedback(validation)
            remember_feedback(feedback)
            print(
                f"[CV] Validator rejected draft at "
                f"{validation['quality_score']}/10",
                flush=True,
            )

        if payload is None or fit_analysis is None or final_validation is None:
            raise TailoredCVError(
                f"CV additions were not approved after {self.max_edit_cycles} "
                f"gap-editor/validator "
                f"cycles. Feedback ledger: "
                f"{' | '.join(feedback_log) or 'No valid model output'}"
            )

        self.output_dir.mkdir(parents=True, exist_ok=True)
        job_id = self._slug(job.get("id"), "job", 30)
        company = self._slug(job.get("company"), "company")
        role = self._slug(job.get("title"), "role")
        filename = f"{company}_{role}_{job_id}.pdf"
        pdf_path = (self.output_dir / filename).resolve()
        audit_path = pdf_path.with_suffix(".json")
        page_count = self.render_payload(
            payload, pdf_path, target_role=self._plain_text(job.get("title"), 100)
        )

        audit = {
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "provider": "openai",
            "model": self.model_name,
            "reasoning_effort": self.reasoning_effort,
            "career_document": str(self.career_document_path),
            "base_cv": str(self.base_cv_path) if self.base_cv_path else None,
            "baseline_cv_json": str(self.baseline_cv_json_path),
            "job": {
                "id": job.get("id"),
                "title": job.get("title"),
                "company": job.get("company"),
                "location": job.get("location"),
                "link": job.get("link"),
                "description": job.get("description"),
            },
            "job_cache": str(cache_path) if cache_path else None,
            "page_count": page_count,
            "fit_analysis": fit_analysis,
            "gap_analysis": final_gap_plan,
            "change_log": final_change_log or [],
            "change_budget": self._change_budget(payload),
            "editing": {
                "mode": "additive_gap_analysis",
                "fixed_typography": self.fixed_typography,
                "max_cycles": self.max_edit_cycles,
                "cycles_used": len(edit_history),
                "final_validator": final_validation,
                "feedback_ledger": feedback_log,
                "history": edit_history,
            },
            "content": payload,
        }
        try:
            audit_path.write_text(
                json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8"
            )
        except OSError as exc:
            try:
                pdf_path.unlink()
            except OSError:
                pass
            raise TailoredCVError(f"Could not write CV audit file: {exc}") from exc
        return TailoredCVResult(pdf_path, audit_path, page_count, fit_analysis)


def _resolve_from_config(config_path: Path, value: str | None) -> Path | None:
    if not value:
        return None
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (config_path.parent / path).resolve()


def main() -> int:
    import yaml

    parser = argparse.ArgumentParser(
        description="Generate one job-tailored CV without running the scraper."
    )
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--job-title", required=True)
    parser.add_argument("--company", required=True)
    parser.add_argument("--job-description-file")
    parser.add_argument("--job-id", default="manual")
    parser.add_argument("--location", default="")
    args = parser.parse_args()

    config_path = Path(args.config).expanduser().resolve()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    tailoring = config.get("cv_tailoring") or {}
    description = ""
    if args.job_description_file:
        description = Path(args.job_description_file).read_text(encoding="utf-8")

    personal_info = dict(config.get("personal_info") or {})
    secrets_path = config_path.parent / "secrets.json"
    if not personal_info.get("email") and secrets_path.is_file():
        try:
            secrets = json.loads(secrets_path.read_text(encoding="utf-8"))
            personal_info["email"] = secrets.get("LINKEDIN_EMAIL", "")
        except (OSError, json.JSONDecodeError):
            pass
    generator = TailoredCVGenerator(
        career_document_path=_resolve_from_config(
            config_path, tailoring.get("career_document_path")
        ),
        base_cv_path=_resolve_from_config(
            config_path, tailoring.get("base_cv_path") or config.get("cv_path")
        ),
        output_dir=_resolve_from_config(
            config_path, tailoring.get("output_dir") or "output/cvs"
        ),
        model_name=tailoring.get("model_name") or "gpt-5.6-sol",
        api_key_path=_resolve_from_config(
            config_path, tailoring.get("api_key_path")
        ),
        reasoning_effort=tailoring.get("reasoning_effort", "high"),
        personal_info=personal_info,
        max_pages=tailoring.get("max_pages", 1),
        canonical_workstreams=tailoring.get("canonical_workstreams"),
        canonical_projects=tailoring.get("canonical_projects"),
        preserved_workstream_bodies=tailoring.get(
            "preserved_workstream_bodies"
        ),
        preserved_projects=tailoring.get("preserved_projects"),
        required_publication_title=tailoring.get(
            "required_publication_title"
        ),
        max_edit_cycles=tailoring.get("max_edit_cycles", 10),
        job_cache_dir=_resolve_from_config(
            config_path, tailoring.get("job_cache_dir") or "output/job_cache"
        ),
        baseline_cv_json_path=_resolve_from_config(
            config_path,
            tailoring.get("baseline_cv_json_path") or "cv_baseline.json",
        ),
        fixed_typography=tailoring.get("fixed_typography", False),
    )
    result = generator.generate_for_job(
        {
            "id": args.job_id,
            "title": args.job_title,
            "company": args.company,
            "location": args.location,
            "description": description,
            "link": "",
        }
    )
    print(f"Created {result.pdf_path} ({result.page_count} pages)")
    print(f"Audit {result.audit_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
