"""Offline examples for the Kannada shortcut grammar; never send Telegram messages."""
import unicodedata
import unittest

from localized_commands import parse_localized_command


class LocalizedCommandsTest(unittest.TestCase):
    def check(self, text, kind, canonical):
        result = parse_localized_command(text)
        self.assertIsNotNone(result, text)
        self.assertEqual((result.kind, result.canonical), (kind, canonical))

    def test_date_in_script_romanized_and_mixed_input(self):
        for text in ("ಇಂದಿನ ದಿನಾಂಕ ಏನು?", "Ivattu date enu?", "ಇವತ್ತು date ಏನು?", "Ivattu yaava dina?"):
            with self.subTest(text=text):
                self.check(text, "date", "What is today's date?")

    def test_time_handles_spacing_case_and_canonical_unicode(self):
        for text in ("ಈಗ ಎಷ್ಟು ಗಂಟೆ?", "Eega   time eshtu?!", "ಇವಾಗ time ಎಷ್ಟು?", unicodedata.normalize("NFD", "ಈಗ ಸಮಯ ಎಷ್ಟು?")):
            with self.subTest(text=text):
                self.check(text, "time", "What time is it?")

    def test_active_reminders_and_history_are_distinct(self):
        for text in ("ನನ್ನ ರಿಮೈಂಡರ್‌ಗಳನ್ನು ತೋರಿಸು", "Nanna reminders torisu", "ನನ್ನ reminders ತೋರಿಸು"):
            self.check(text, "reminder_list", "/remind")
        for text in ("ನನ್ನ ರಿಮೈಂಡರ್ ಇತಿಹಾಸ ತೋರಿಸು", "reminder history torisu", "ನನ್ನ reminder status ಏನು?"):
            self.check(text, "reminder_history", "reminder history")

    def test_one_time_reminders_preserve_original_subject(self):
        for text, subject, mins in (
            ("ನನಗೆ ೫ ನಿಮಿಷದ ನಂತರ ನೀರು ಕುಡಿಯಲು ನೆನಪಿಸು", "ನೀರು ಕುಡಿಯಲು", 5),
            ("nanage 10 nimisha aadmele Drink  Water remind maadu", "Drink  Water", 10),
            ("ನನಗೆ 2 hours ಆದ್ಮೇಲೆ ವಿಶ್ರಾಂತಿ ತೆಗೆದುಕೊಳ್ಳಲು ನೆನಪಿಸು", "ವಿಶ್ರಾಂತಿ ತೆಗೆದುಕೊಳ್ಳಲು", 120),
            ("nanage aidu nimisha nantara neeru kudiyalu nenapisu", "neeru kudiyalu", 5),
        ):
            with self.subTest(text=text):
                self.check(text, "reminder_create", f"remind me to {subject} in {mins} minutes")

    def test_noncommands_english_and_other_languages_are_not_intercepted(self):
        for text in ("", "What time is it?", "/remind", "hola", "ಇದು ಕೇವಲ ಉದಾಹರಣೆ",
                     "Translate 'ivattu date enu?'", '"nanna reminders torisu"', "nanna reminders torisu beda",
                     "nanna reminders torisu, then delete them", "nanna reminders\ntorisu",
                     "reminder cancel maadu", "nanage ivattu 5 pm nenapisu", "nanage 10 nimisha nantara nenapisu"):
            with self.subTest(text=text):
                self.assertIsNone(parse_localized_command(text))

    def test_ambiguous_compound_recurring_and_external_actions_do_not_become_writes(self):
        for text in (
            "nanage 5 nimisha nantara send Sam a message remind maadu",
            "nanage 5 nimisha nantara drink water and call Sam remind maadu",
            "ನನಗೆ ೫ ನಿಮಿಷದ ನಂತರ ಅನಿತಾಗೆ ಸಂದೇಶ ಕಳುಹಿಸಲು ನೆನಪಿಸು",
            "ಪ್ರತಿದಿನ ನನಗೆ ೫ ನಿಮಿಷದ ನಂತರ ನೀರು ಕುಡಿಯಲು ನೆನಪಿಸು",
            "nanage 5 nimisha nantara drink water remind maadbeda",
            "nanage 5 nimisha nantara drink water remind maadu?",
            "nanage 0 minutes nantara drink water remind maadu",
            "nanage -1 minutes nantara drink water remind maadu",
            "nanage 99999 hours nantara drink water remind maadu",
            "nanage 5 minutes nantara drink\nwater remind maadu",
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse_localized_command(text))
