from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
from test_regressions import IsolatedTest, ai_agent


class ModelRecoveryTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.client = self.stack.enter_context(patch.object(ai_agent, "openai_client", Mock()))
        self.stack.enter_context(patch.object(ai_agent, "_openai_retry_at", 0))
        self.clock = self.stack.enter_context(patch.object(ai_agent, "monotonic"))
        self.clock.return_value = 1000
        self.complete = self.client.chat.completions.create
        self.response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Ready"))])

    def rate_limit(self, code, headers=None):
        response = httpx.Response(429, headers=headers, request=httpx.Request("POST", "https://example.invalid"))
        return ai_agent.openai.RateLimitError("429 confidential error detail", response=response,
                                               body={"code": code})

    def test_temporary_limit_falls_back_and_recovers_after_retry_after(self):
        self.complete.side_effect = [self.rate_limit("rate_limit_exceeded", {"retry-after": "8"}), self.response]
        with patch.object(ai_agent, "query_gemini_agent", return_value="Fallback") as fallback:
            self.assertEqual(ai_agent.query_agent("practice english"), "Fallback")
            self.clock.return_value += 7
            self.assertEqual(ai_agent.query_agent("practice english"), "Fallback")
            self.assertEqual(self.complete.call_count, 1)
            self.clock.return_value += 1
            self.assertEqual(ai_agent.query_agent("practice english"), "Ready")
            self.assertEqual(fallback.call_count, 2)

    def test_quota_error_backs_off_and_later_recovers_without_restart(self):
        self.complete.side_effect = [self.rate_limit("insufficient_quota"), self.response]
        with self.assertLogs(ai_agent.logger, level="INFO") as logs:
            self.assertIsNone(ai_agent.query_openai("hello"))
        self.assertNotIn("$0", " ".join(logs.output))
        self.assertNotIn("confidential", " ".join(logs.output))
        self.clock.return_value += 60
        self.assertIsNone(ai_agent.query_openai("hello"))
        self.assertEqual(self.complete.call_count, 1)
        self.clock.return_value += 3600
        self.assertEqual(ai_agent.query_openai("hello"), "Ready")

    def test_http_date_and_milliseconds_delays(self):
        future = format_datetime(datetime.now(timezone.utc) + timedelta(minutes=5), usegmt=True)
        for headers, early, late in (({"retry-after": future}, 200, 400),
                                     ({"retry-after-ms": "1500"}, 1, 2)):
            self.complete.reset_mock()
            self.complete.side_effect = [self.rate_limit("rate_limit_exceeded", headers), self.response]
            self.assertIsNone(ai_agent.query_openai("hello"))
            start = self.clock.return_value
            self.clock.return_value = start + early
            self.assertIsNone(ai_agent.query_openai("hello"))
            self.assertEqual(self.complete.call_count, 1)
            self.clock.return_value = start + late
            self.assertEqual(ai_agent.query_openai("hello"), "Ready")
