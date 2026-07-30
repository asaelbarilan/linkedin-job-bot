import json
import tempfile
import unittest
from pathlib import Path

from account_credentials import AccountCredentialStore, password_policy_gaps
from analyzer import JobAnalyzer
from external_apply import (
    ExternalApplyOutcome,
    detect_ats_provider,
    normalize_submit_mode,
    review_screenshot_path,
    safe_filename,
)
from scraper import LinkedInScraper


class ExternalApplyPolicyTests(unittest.TestCase):
    def test_detects_supported_ats_hosts(self):
        cases = {
            "https://jobs.apple.com/en-us/details/123/example": "apple",
            "https://boards.greenhouse.io/acme/jobs/1": "greenhouse",
            "https://jobs.lever.co/acme/123": "lever",
            "https://jobs.ashbyhq.com/acme/123": "ashby",
            "https://acme.wd5.myworkdayjobs.com/en-US/jobs": "workday",
            "https://jobs.smartrecruiters.com/Acme/123": "smartrecruiters",
            "https://www.comeet.com/jobs/acme/123": "comeet",
            "https://apply.workable.com/acme/j/123": "workable",
            "https://acme.recruitee.com/o/job": "recruitee",
            "https://acme.teamtailor.com/jobs/123": "teamtailor",
            "https://careers-acme.icims.com/jobs/123": "icims",
            "https://acme.bamboohr.com/careers/123": "bamboohr",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(detect_ats_provider(url), expected)

    def test_unknown_or_invalid_urls_are_generic(self):
        self.assertEqual(
            detect_ats_provider("https://careers.example.com/jobs/123"),
            "generic",
        )
        self.assertEqual(detect_ats_provider("not a valid url"), "generic")

    def test_submit_mode_defaults_to_review(self):
        self.assertEqual(normalize_submit_mode(None), "review")
        self.assertEqual(normalize_submit_mode("unexpected"), "review")
        self.assertEqual(normalize_submit_mode("AUTOMATIC"), "automatic")

    def test_outcome_serializes_all_audit_fields(self):
        outcome = ExternalApplyOutcome(
            status="manual_required",
            provider="workday",
            apply_url="https://example.test/apply",
            reason="Required fields could not be answered safely.",
            missing_fields=["Salary expectation"],
            screenshot_path="output/review.png",
        )
        self.assertEqual(
            outcome.as_dict(),
            {
                "status": "manual_required",
                "provider": "workday",
                "apply_url": "https://example.test/apply",
                "reason": "Required fields could not be answered safely.",
                "missing_fields": ["Salary expectation"],
                "screenshot_path": "output/review.png",
            },
        )

    def test_review_screenshot_path_is_local_and_sanitized(self):
        with tempfile.TemporaryDirectory() as directory:
            path = review_screenshot_path(
                directory, "Job / 123", "Greenhouse"
            )
            self.assertEqual(path.parent, Path(directory))
            self.assertEqual(path.name, "job-123_greenhouse_review.png")
            self.assertTrue(path.parent.is_dir())

    def test_safe_filename_has_a_fallback(self):
        self.assertEqual(safe_filename("   "), "application")

    def test_account_credentials_prefer_host_then_provider_then_default(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "accounts.json"
            path.write_text(
                json.dumps(
                    {
                        "default": {
                            "email": "default@candidate.test",
                            "password": "default-secret",
                        },
                        "providers": {
                            "workday": {
                                "mail": "workday@candidate.test",
                                "password": "workday-secret",
                            },
                            "apple": {
                                "email": "your-apple-account@example.com",
                                "password": "your-apple-account-password",
                            }
                        },
                        "hosts": {
                            "tenant.example.com": {
                                "email": "tenant@candidate.test",
                                "password": "tenant-secret",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            store = AccountCredentialStore(path)
            tenant = store.get(
                "workday", "https://tenant.example.com/apply"
            )
            provider = store.get(
                "workday", "https://other.example.com/apply"
            )
            default = store.get(
                "greenhouse", "https://unknown.example.com/apply"
            )
            placeholder = store.get(
                "apple", "https://idmsa.apple.com/signin"
            )
            self.assertEqual(tenant.email, "tenant@candidate.test")
            self.assertEqual(provider.email, "workday@candidate.test")
            self.assertEqual(default.email, "default@candidate.test")
            self.assertEqual(placeholder.email, "default@candidate.test")
            self.assertNotIn("tenant-secret", repr(tenant))

    def test_password_policy_reports_requirements_without_echoing_password(self):
        weak = password_policy_gaps("lowercase")
        self.assertIn("an uppercase letter", weak)
        self.assertIn("a number", weak)
        self.assertIn("a special character", weak)
        self.assertEqual(password_policy_gaps("ValidPass9!"), [])


class ExternalActionTests(unittest.IsolatedAsyncioTestCase):
    async def test_workday_login_route_is_not_treated_as_account_creation(self):
        scraper = LinkedInScraper("", "")
        self.assertFalse(
            scraper._is_account_creation_screen(
                "https://tenant.example.com/en-US/site/login",
                "Sign In or Create Account",
            )
        )
        self.assertTrue(
            scraper._is_account_creation_screen(
                "https://tenant.example.com/job/apply/applyManually",
                "Create Account Verify New Password",
            )
        )

    async def test_account_fields_are_scoped_to_active_modal(self):
        class Root:
            async def is_visible(self):
                return True

        modal = Root()

        class Page:
            async def query_selector_all(self, selector):
                if selector == "[role='dialog'][aria-modal='true']":
                    return [modal]
                return []

        root = await LinkedInScraper("", "")._active_account_root(Page())
        self.assertIs(root, modal)

    async def test_account_fields_can_be_scoped_to_authentication_frame(self):
        class Control:
            async def is_visible(self):
                return True

        class Frame:
            async def query_selector_all(self, _selector):
                return [Control()]

        frame = Frame()

        class Page:
            main_frame = object()
            frames = [main_frame, frame]

            async def query_selector_all(self, _selector):
                return []

        root = await LinkedInScraper("", "")._active_account_root(Page())
        self.assertIs(root, frame)

    async def test_custom_role_button_is_a_supported_action(self):
        class Candidate:
            async def is_visible(self):
                return True

            async def is_disabled(self):
                return False

            async def scroll_into_view_if_needed(self, timeout):
                self.scroll_timeout = timeout

            async def evaluate(self, _script):
                return True

            async def inner_text(self):
                return ""

            async def get_attribute(self, name):
                return "Create Account" if name == "aria-label" else None

        class Page:
            selector = ""

            async def query_selector_all(self, selector):
                self.selector = selector
                return [Candidate()]

        page = Page()
        action = await LinkedInScraper("", "")._find_external_action(
            page, ("Create Account",)
        )

        self.assertIsNotNone(action)
        self.assertIn("[role='button']", page.selector)


class VisionPlanValidationTests(unittest.TestCase):
    def test_rejects_fill_action_on_link(self):
        valid, reason = JobAnalyzer._validate_application_plan(
            {
                "screen_state": "job_page",
                "action": "fill",
                "element_id": "agent-1",
            },
            [
                {
                    "id": "agent-1",
                    "tag": "a",
                    "type": "",
                    "label": "Apple",
                    "disabled": False,
                }
            ],
        )
        self.assertFalse(valid)
        self.assertIn("should not be filled", reason)

    def test_accepts_application_start_click(self):
        valid, reason = JobAnalyzer._validate_application_plan(
            {
                "screen_state": "job_page",
                "action": "click",
                "element_id": "agent-5",
            },
            [
                {
                    "id": "agent-5",
                    "tag": "button",
                    "type": "",
                    "label": "Submit Resume",
                    "disabled": False,
                }
            ],
        )
        self.assertTrue(valid)
        self.assertEqual(reason, "")

    def test_rejects_unrelated_job_page_link(self):
        valid, reason = JobAnalyzer._validate_application_plan(
            {
                "screen_state": "job_page",
                "action": "click",
                "element_id": "agent-1",
            },
            [
                {
                    "id": "agent-1",
                    "tag": "a",
                    "type": "",
                    "label": "Apple",
                    "disabled": False,
                },
                {
                    "id": "agent-5",
                    "tag": "button",
                    "type": "",
                    "label": "Submit Resume",
                    "disabled": False,
                },
            ],
        )
        self.assertFalse(valid)
        self.assertIn("must start", reason)

    def test_rejects_interactive_action_on_blocked_security_screen(self):
        valid, reason = JobAnalyzer._validate_application_plan(
            {
                "screen_state": "blocked",
                "action": "click",
                "element_id": "agent-2",
            },
            [
                {
                    "id": "agent-2",
                    "tag": "button",
                    "type": "button",
                    "label": "Unlock account",
                    "disabled": False,
                }
            ],
        )
        self.assertFalse(valid)
        self.assertIn("blocked screen", reason)


if __name__ == "__main__":
    unittest.main()
