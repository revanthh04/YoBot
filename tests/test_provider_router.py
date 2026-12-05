import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import provider_router as router


class ApiError(Exception):
    def __init__(self, status, reason=None, headers=None, message="secret request material"):
        super().__init__(message)
        self.code = status
        self.details = {"error": {"status": reason, "message": message}}
        self.response = SimpleNamespace(headers=headers or {})


class ProviderRouterTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.dict(os.environ, {"GEMINI_API_KEY": "test-google", "OPENAI_API_KEY": "test-open",
                                         "XAI_API_KEY": "test-x", "GEMINI_MODELS": "one,two"}, clear=True),
                  patch.object(router, "_state", router._Health())):
            p.start()
            self.addCleanup(p.stop)
        self.client = Mock()
        p = patch.object(router, "_client", return_value=self.client)
        self.factory = p.start()
        self.addCleanup(p.stop)

    def test_account_error_skips_siblings_and_recovers_on_another_provider(self):
        primary = Mock(side_effect=ApiError(400, "FAILED_PRECONDITION"))
        backup = Mock(side_effect=[ApiError(401), "answer"])
        self.assertEqual(router.run("text", primary, backup), "answer")
        primary.assert_called_once_with("one")
        self.assertEqual([c.args[0] for c in backup.call_args_list], ["openai", "xai"])
        self.assertIn("project", router.status_text().lower())
        notice = router.take_alert()
        self.assertIn("Gemini", notice)
        self.assertIn("OpenAI", notice)
        self.assertNotIn("secret", notice)
        self.assertIsNone(router.take_alert())

    def test_invalid_json_and_empty_result_fall_through_before_saving(self):
        primary = Mock(return_value=" ")
        backup = Mock(side_effect=["malformed", '{"reply":"ready"}'])
        self.assertEqual(router.run("text", primary, backup, validate=json.loads), {"reply": "ready"})

    def test_exhausted_budget_honors_retry_after_then_recovers(self):
        when = [1000]
        backup = Mock(side_effect=[ApiError(429, headers={"retry-after-ms": "2500"}), "ok"])
        with patch.object(router, "monotonic", side_effect=lambda: when[0]):
            with self.assertRaises(router.ProvidersUnavailable) as err:
                router.run("text", None, backup, providers=("openai",))
            self.assertEqual(err.exception.reasons, {"rate_limit"})
            when[0] += 2
            with self.assertRaises(router.ProvidersUnavailable):
                router.run("text", None, backup, providers=("openai",))
            self.assertEqual(backup.call_count, 1)
            when[0] += 1
            self.assertEqual(router.run("text", None, backup, providers=("openai",)), "ok")

    def test_uncertain_side_effect_never_rotates(self):
        primary = Mock(side_effect=router.UnsafeToReplay())
        backup = Mock()
        with self.assertRaises(router.UnsafeToReplay):
            router.run("tools", primary, backup)
        primary.assert_called_once()
        backup.assert_not_called()

    def test_missing_keys_and_manual_status_need_no_network(self):
        with patch.dict(os.environ, {}, clear=True):
            for provider in ("Gemini", "OpenAI", "Grok"):
                self.assertIn(provider, router.status_text())
            with self.assertRaises(router.ProvidersUnavailable) as err:
                router.run("image", Mock(), Mock())
            self.assertEqual(err.exception.reasons, {"missing"})
            self.assertIn("XAI_API_KEY", router.take_alert())
            self.assertIsNone(router.take_alert())
        self.factory.assert_not_called()

    def test_probe_only_checks_each_configured_provider_once(self):
        self.client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="OK"))])
        with patch.dict(os.environ, {"XAI_API_KEY": ""}):
            primary = Mock(side_effect=ApiError(404))
            report = router.probe(primary)
            primary.assert_called_once_with("one")
            self.assertIn("OpenAI", report)
            self.assertIn("answered", report.lower())
            self.client.chat.completions.create.assert_called_once()
            args = self.client.chat.completions.create.call_args.kwargs
            self.assertEqual(args["messages"], [{"role": "user", "content": "Reply OK."}])

    def test_xai_speech_fixed_endpoint_and_original_content(self):
        self.client.post.return_value = {"text": "heard"}
        self.assertEqual(router.transcribe_xai(self.client, "grok-voice-transcribe-2.0",
                                              "voice.ogg", b"data", "audio/ogg"), "heard")
        args, kwargs = self.client.post.call_args
        self.assertEqual(args, ("/stt",))
        self.assertEqual(kwargs["files"], {"file": ("voice.ogg", b"data", "audio/ogg")})
