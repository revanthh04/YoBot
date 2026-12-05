import asyncio
import base64
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_regressions import IsolatedTest, OTHER, SERVICES, ai_agent, bot, config
import checkin_service
import provider_router
import speech_input


class MediaProviderTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "GEMINI_API_KEY": "test-gemini", "OPENAI_API_KEY": "test-openai", "XAI_API_KEY": "test-xai",
            "GEMINI_MODELS": "gemini-test", "OPENAI_MODELS": "gpt-test", "XAI_MODELS": "grok-test",
        }))
        self.stack.enter_context(patch.object(provider_router, "_state", provider_router._Health()))
        self.openai, self.xai = Mock(), Mock()
        self.stack.enter_context(patch.object(provider_router, "_client",
            side_effect=lambda provider, key: {"openai": self.openai, "xai": self.xai}[provider]))
        self.google = self.stack.enter_context(patch.object(ai_agent.genai_client.models, "generate_content",
            side_effect=RuntimeError("fixture cloud outage")))

    @staticmethod
    def completion(text):
        message = SimpleNamespace(content=text, refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])

    def test_image_uses_same_bytes_and_caption_on_fallback(self):
        image = b"\x89PNG\r\n\x1a\n" + b"fixture"
        self.openai.chat.completions.create.return_value = self.completion("A desk.")
        self.assertEqual(ai_agent.analyze_image(image, "What is here?"), "A desk.")
        parts = self.openai.chat.completions.create.call_args.kwargs["messages"][-1]["content"]
        self.assertIn({"type": "text", "text": "What is here?"}, parts)
        url = next(part["image_url"]["url"] for part in parts if part["type"] == "image_url")
        self.assertEqual(url, "data:image/png;base64," + base64.b64encode(image).decode())
        self.xai.chat.completions.create.assert_not_called()

    def test_bad_receipt_amount_advances_provider_and_redelivery_saves_once(self):
        self.google.side_effect = None
        self.google.return_value = SimpleNamespace(text='{"amount":true}')
        self.openai.chat.completions.create.return_value = self.completion('{"amount":"Infinity"}')
        self.xai.chat.completions.create.return_value = self.completion('{"amount":79,"description":"Lunch"}')
        update = SimpleNamespace(update_id=183, effective_user=SimpleNamespace(id=OTHER, first_name="Guest"),
            effective_chat=SimpleNamespace(id=OTHER, type="private"),
            message=SimpleNamespace(caption="Log receipt", photo=[SimpleNamespace(file_id="fixture")]))
        file = SimpleNamespace(download_to_memory=AsyncMock(side_effect=lambda buf: buf.write(b"image")))
        ctx = SimpleNamespace(bot=SimpleNamespace(get_file=AsyncMock(return_value=file), send_chat_action=AsyncMock()))
        with patch.object(bot, "send_rich_reply", new_callable=AsyncMock) as reply:
            asyncio.run(bot.handle_photo(update, ctx))
            self.assertIn("79.00", reply.await_args.args[1])
            asyncio.run(bot.handle_photo(update, ctx))
            self.assertIn("79.00", reply.await_args.args[1])
        self.xai.chat.completions.create.assert_called_once()
        with config.user_context(OTHER):
            self.assertEqual([r["amount"] for r in SERVICES["expenses"].get_recent_expenses()], [79.0])

    def test_ambiguous_expense_write_is_never_replayed(self):
        self.openai.chat.completions.create.return_value = self.completion('{"amount":42}')
        with patch.object(ai_agent.expenses_service, "log_expense", side_effect=RuntimeError("after commit")) as write:
            for _ in range(2):
                result = ai_agent.parse_receipt_image(b"fixture", request_id=40)
                self.assertFalse(result["success"])
                self.assertIn("/expenses", result["message"])
            write.assert_called_once()

    def test_voice_transcribes_through_xai_after_empty_openai_response(self):
        self.openai.audio.transcriptions.create.return_value = SimpleNamespace(text="   ")
        audio = speech_input.as_wav(bytes(1600))
        with patch.object(provider_router, "transcribe_xai", return_value="A clear question") as transcribe:
            self.assertEqual(ai_agent.transcribe_audio(audio), "A clear question")
        _, _, name, uploaded, mime = transcribe.call_args.args
        self.assertTrue(name.endswith(".wav"))
        self.assertEqual(mime, "audio/wav")
        self.assertEqual(speech_input.short_pcm(uploaded), bytes(1600))
        self.openai.audio.transcriptions.create.assert_called_once()

    def test_email_and_review_reject_malformed_fields_before_fallback(self):
        self.google.side_effect = None
        self.google.return_value = SimpleNamespace(text='{"subject": "Here", "body": "", "remaining": 1}')
        self.openai.chat.completions.create.side_effect = [
            self.completion('{"subject":"Book","body":"Please send the book."}'),
            self.completion('{"remaining":"Read ten pages","unknown":""}'),
        ]
        draft = ai_agent.rewrite_email_draft({"subject":"book","body":"send book"}, "formal")
        self.assertEqual(draft["body"], "Please send the book.")
        self.assertEqual(checkin_service.review_day("Read 20 pages", "Read 10 pages"),
                         {"remaining":"Read ten pages", "unknown":""})
        self.assertEqual(self.openai.chat.completions.create.call_count, 2)
