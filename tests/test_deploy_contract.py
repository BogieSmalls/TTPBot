from pathlib import Path
import unittest


class DeploymentDocumentationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[1]
        cls.env = (cls.root / "deploy" / "ttpbot.env.example").read_text()
        cls.readme = (cls.root / "README.md").read_text()
        cls.runbook = (cls.root / "docs" / "oci-service-runbook.md").read_text()
        cls.all_text = "\n".join((cls.env, cls.readme, cls.runbook))

    def test_env_example_has_exact_safe_runtime_contract(self):
        expected = {
            "TTPBOT_RACETIME_ORIGIN",
            "TTPBOT_CATEGORY_SLUG",
            "TTPBOT_RACETIME_CLIENT_ID",
            "TTPBOT_RACETIME_CLIENT_SECRET",
            "TTPBOT_DISCORD_WEBHOOK_URL",
            "TTPBOT_RACE_SEEKERS_ROLE_ID",
            "TTPBOT_Z1RR_DISCORD_URL",
            "TTPBOT_Z1RR_RACEROOM_URL",
            "TTPBOT_DATA_DIR",
            "TTPBOT_ENVIRONMENT",
            "TTPBOT_COMMUNITY_ROOMS",
            "TTPBOT_LEAGUE_ENABLED",
            "TTPBOT_LEAGUE_SCHEDULE_URL",
            "TTPBOT_LEAGUE_DISCORD_WEBHOOK_URL",
            "TTPBOT_LEAGUE_DISCORD_BOT_TOKEN",
            "TTPBOT_LEAGUE_SCHEDULING_CHANNEL_ID",
            "TTPBOT_LIVEOPS_THREAD_ID",
            "TTPBOT_PORTAL_URL", "Z1RR_TC_CHAT_TOKEN",
            "TTPBOT_LEAGUE_RESULTS_ENABLED",
            "TTPBOT_GRACE_ENABLED",
            "TTPBOT_GRACE_ENFORCED",
            "TTPBOT_GRACE_SEASON",
            "Z1RR_AUTUMN_ENABLED",
            "Z1RR_AUTUMN_EDITION",
            "Z1RR_CORTO_ENABLED", "Z1RR_CORTO_EDITION",
            "Z1RR_CORTO_SCHEDULE_URL", "TTPBOT_CORTO_DISCORD_CHANNEL_ID",
            "Z1RR_TTP_ENABLED", "Z1RR_TTP_EDITION",
            "Z1RR_ENGINE_URL",
            "Z1RR_ENGINE_TOKEN",
            "TTPBOT_AUTUMN_DISCORD_CHANNEL_ID",
            "TTPBOT_AUTUMN_DISCORD_BOT_TOKEN",
            "TTPBOT_AUTUMN_DISCORD_WEBHOOK_URL",
            "Z1RR_ROSTER_URL", "Z1RR_ROSTER_TOKEN",
            "Z1RR_ROSTER_ENVIRONMENT", "Z1RR_BOOTH_TOKEN",
            "Z1RR_CHAT_CONTEXT_URL", "Z1RR_CHAT_CONTEXT_TOKEN", "Z1RR_CHAT_CONTEXT_ENVIRONMENT",
            "LEAGUE_READ_MODEL_URL", "LEAGUE_READ_MODEL_TOKEN", "LEAGUE_READ_MODEL_ENVIRONMENT",
            "LEAGUE_CENTRAL_STAFFING",
            "LEAGUE_COOP_FOUR_RACER_BOOTH",
            "TTPBOT_NIGHTLY_BOOTHS_ENABLED", "TTPBOT_NIGHTLY_EDITION", "TTPBOT_NIGHTLY_ACTOR",
            "COMPETITIONS_URL", "COMPETITIONS_ENVIRONMENT", "COMPETITIONS_READER_TOKEN", "COMPETITIONS_BOT_TOKEN",
            "Z1RR_FLAGSETS_URL", "Z1RR_FLAGSETS_CACHE", "Z1RR_SEASONS_URL", "Z1RR_TTPBOT_SETTINGS_URL",
        }
        variables = {
            line.split("=", 1)[0]
            for line in self.env.splitlines()
            if line and not line.startswith("#") and "=" in line
        }
        self.assertEqual(variables, expected)
        for secret in (
            "TTPBOT_RACETIME_CLIENT_ID",
            "TTPBOT_RACETIME_CLIENT_SECRET",
            "TTPBOT_DISCORD_WEBHOOK_URL",
            "TTPBOT_RACE_SEEKERS_ROLE_ID",
            "TTPBOT_Z1RR_DISCORD_URL",
            "TTPBOT_LEAGUE_DISCORD_WEBHOOK_URL",
            "TTPBOT_LEAGUE_DISCORD_BOT_TOKEN",
            "Z1RR_ROSTER_TOKEN", "Z1RR_BOOTH_TOKEN",
            "LEAGUE_READ_MODEL_TOKEN",
        ):
            line = next(line for line in self.env.splitlines() if line.startswith(secret + "="))
            self.assertEqual(line, secret + "=")
        self.assertNotIn("TTPBOT_Z1R_WEBHOOK_URL", self.all_text)

    def test_both_outcomes_and_preflight_are_documented(self):
        for value in (
            "https://racetime.gg",
            "https://raceroom.z1rracing.com",
            "TTPBOT_CATEGORY_SLUG=z1rr",
            "--check-config",
            "--probe",
            "destination_key",
        ):
            self.assertIn(value, self.all_text)
        self.assertIn("root:ttpbot", self.runbook)
        self.assertIn("0640", self.runbook)
        self.assertIn("requirements.lock", self.runbook)

    def test_cutover_and_rollback_are_fail_closed_and_single_scheduler(self):
        cutover_terms = (
            "ROOM_OPEN_MINUTES_BEFORE + 10",
            "stop and disable",
            "verify the process and scheduler lock are absent",
            "back up",
            "migrate",
            "atomically",
            "--check-config",
            "--probe",
            "exactly one scheduler lock",
            "observe the next room",
            "do not delete",
        )
        for term in cutover_terms:
            self.assertIn(term.lower(), self.runbook.lower())
        rollback_terms = (
            "stop the new scheduler first",
            "restore the prior release, environment, and state as one set",
            "probe the old destination",
            "counterpart room",
            "never run both schedulers",
        )
        for term in rollback_terms:
            self.assertIn(term.lower(), self.runbook.lower())

    def test_preflight_wrapper_sources_service_environment(self):
        wrapper = (self.root / "deploy" / "ttpbot-preflight").read_text()
        self.assertIn("/etc/ttpbot.env", wrapper)
        self.assertIn("set -a", wrapper)
        self.assertIn("--check-config", wrapper)
        self.assertIn("--probe", wrapper)
        self.assertNotIn("startrace", wrapper)
        self.assertNotIn("webhook", wrapper.lower())

    def test_docs_require_secret_redaction_and_first_room_acceptance(self):
        for term in (
            "never print",
            "room URL",
            "one Discord announcement",
            "created_races.json",
            "sent_webhooks.json",
        ):
            self.assertIn(term, self.all_text)


if __name__ == "__main__":
    unittest.main()
