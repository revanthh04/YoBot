import asyncio
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from test_regressions import IsolatedTest, ai_agent, bot, config
import speech_input


class VoiceRecoveryTests(IsolatedTest):
    def test_short_clip_sent_to_cloud_is_complete_pcm_wav(self):
        raw = b"\x10\x01" * 1600
        with patch.object(ai_agent.genai_client.models, "generate_content",
                          return_value=SimpleNamespace(text="Ready")) as generate:
            self.assertEqual(ai_agent.transcribe_audio(speech_input.as_wav(raw)), "Ready")
        part = generate.call_args.kwargs["contents"][1].inline_data
        self.assertEqual(part.mime_type, "audio/wav")
        self.assertEqual(speech_input.short_pcm(part.data), raw)

    def test_silence_has_no_local_transcript(self):
        self.assertEqual(speech_input._recognize("unused", bytes(4000)), "")

    def test_long_clip_is_never_transcribed_as_a_partial_local_command(self):
        clip = speech_input.as_wav(bytes((speech_input.LOCAL_SECONDS + 1) * speech_input.RATE * 2))
        with patch.object(speech_input, "_model_path", side_effect=AssertionError("should not load model")):
            with self.assertRaisesRegex(speech_input.SpeechUnavailable, "45 seconds"):
                speech_input.local_transcript(clip)

    def test_damaged_model_download_is_not_cached(self):
        from unittest.mock import MagicMock
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = (b"bad model",)
        with tempfile.TemporaryDirectory() as tmp, patch("platformdirs.user_cache_path", return_value=Path(tmp)), patch(
                "requests.get", return_value=response), self.assertRaisesRegex(ValueError, "verification"):
            try:
                speech_input._model_path()
            finally:
                self.assertEqual(list((Path(tmp) / "voice").iterdir()), [])

    def voice_update(self, original=None):
        clip = SimpleNamespace(file_id="test", file_size=100, duration=3)
        message = SimpleNamespace(voice=clip, audio=None, reply_to_message=original,
                                  reply_text=AsyncMock(), reply_voice=AsyncMock())
        update = SimpleNamespace(update_id=333, effective_user=SimpleNamespace(
            id=config.ADMIN_USER_ID, first_name="Owner"), effective_chat=SimpleNamespace(
            type="private", id=config.ADMIN_USER_ID), message=message)
        file = SimpleNamespace(download_to_memory=AsyncMock(side_effect=lambda buf: buf.write(b"OggStest")))
        context = SimpleNamespace(bot=SimpleNamespace(id=99, get_file=AsyncMock(return_value=file),
                                    send_chat_action=AsyncMock(), send_message=AsyncMock()))
        return update, context

    def test_failed_cloud_speech_still_answers_read_only_lookup(self):
        update, context = self.voice_update()
        from speech_input import SpeechUnavailable
        with patch.object(ai_agent, "transcribe_audio", side_effect=SpeechUnavailable()), patch(
                "speech_input.local_transcript", return_value="Did she reply?"):
            asyncio.run(bot.handle_voice(update, context))
        self.assertTrue(any("no check-in reply" in c.args[0].lower() for c in update.message.reply_text.await_args_list))
        context.bot.send_message.assert_not_awaited()

    def test_local_transcript_with_action_or_prompt_reply_requires_review(self):
        from speech_input import SpeechUnavailable
        prompt = SimpleNamespace(from_user=SimpleNamespace(id=99), text="YoBot daily check-in")
        for text, original in (("Ask Aishwarya: Are you home?", None), ("Did she reply?", prompt)):
            update, context = self.voice_update(original)
            with patch.object(ai_agent, "transcribe_audio", side_effect=SpeechUnavailable()), patch(
                    "speech_input.local_transcript", return_value=text), patch.object(ai_agent, "query_agent") as act:
                asyncio.run(bot.handle_voice(update, context))
            self.assertIn(text, update.message.reply_text.await_args.args[0])
            act.assert_not_called()
            context.bot.send_message.assert_not_awaited()

    def test_voice_acknowledgment_precedes_download(self):
        update, context = self.voice_update()

        async def download_starts(_file_id):
            update.message.reply_text.assert_awaited_once_with(
                "I got your voice note. I’m transcribing it now."
            )
            return SimpleNamespace(download_to_memory=AsyncMock())

        context.bot.get_file.side_effect = download_starts
        with patch.object(ai_agent, "transcribe_audio", side_effect=speech_input.SpeechUnavailable()), \
             patch.object(speech_input, "local_transcript", return_value="Remind me to pack"):
            asyncio.run(bot.handle_voice(update, context))
        context.bot.get_file.assert_awaited_once_with("test")
        self.assertIn("Remind me to pack", update.message.reply_text.await_args.args[0])

    def test_download_failure_gives_a_safe_text_alternative(self):
        update, context = self.voice_update()
        context.bot.get_file.side_effect = RuntimeError("private error with token")
        asyncio.run(bot.handle_voice(update, context))
        answer = update.message.reply_text.await_args.args[0]
        self.assertIn("text", answer.lower())
        self.assertNotIn("token", answer)

    def test_scheduler_health_reports_only_a_completed_tick(self):
        with patch.object(bot, "last_checkin_tick", 0), patch.object(bot.clock, "time", return_value=1234):
            with patch.object(bot.checkin_service, "tick", new=AsyncMock(side_effect=OSError)):
                with self.assertRaises(OSError):
                    asyncio.run(bot.run_checkin_tick(None))
            self.assertEqual(bot.last_checkin_tick, 0)
            with patch.object(bot.checkin_service, "tick", new=AsyncMock()):
                asyncio.run(bot.run_checkin_tick(None))
            h = bot.HealthCheckHandler.__new__(bot.HealthCheckHandler)
            h.path, h.wfile = "/", io.BytesIO()
            with patch.object(h, "send_response"), patch.object(h, "send_header"), patch.object(h, "end_headers"):
                h.do_GET()
            self.assertEqual(json.loads(h.wfile.getvalue())["last_checkin_tick"], 1234)
