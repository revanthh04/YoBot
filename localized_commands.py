"""Small, offline Kannada shortcuts. None means leave the original input alone.

Only the imperative, personal duration + activity grammar below can yield a
write. This is intentionally not translation or a general action classifier.
"""
from dataclasses import dataclass
import re
import unicodedata


@dataclass(frozen=True)
class LocalizedCommand:
    kind: str
    canonical: str


_DATE = LocalizedCommand("date", "What is today's date?")
_TIME = LocalizedCommand("time", "What time is it?")
_LIST = LocalizedCommand("reminder_list", "/remind")
_HISTORY = LocalizedCommand("reminder_history", "reminder history")


def _key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


_READ = {}


def _register(command, phrases):
    for phrase in phrases.split("|"):
        _READ[_key(phrase)] = command


_register(_DATE, "ಇಂದಿನ ದಿನಾಂಕ ಏನು|ಇವತ್ತಿನ ದಿನಾಂಕ ಏನು|ಇವತ್ತು ಯಾವ ದಿನ|ಇವತ್ತು ಯಾವ ತಾರೀಕು|ಇವತ್ತು date ಏನು|ಇವತ್ತು ಡೇಟ್ ಏನು|ivattu date enu|ivattu yaava date|ivattu yaava dina|ivattina date enu")
_register(_TIME, "ಈಗ ಎಷ್ಟು ಗಂಟೆ|ಈಗ ಸಮಯ ಎಷ್ಟು|ಈಗ ಎಷ್ಟು ಹೊತ್ತು|ಈಗ ಟೈಮ್ ಎಷ್ಟು|ಈಗ time ಎಷ್ಟು|ಇವಾಗ time ಎಷ್ಟು|ಇವಾಗ ಎಷ್ಟು ಗಂಟೆ|ಎಷ್ಟು ಗಂಟೆ|eega time eshtu|iga time eshtu|ivaga time eshtu|eega eshtu gante|iga eshtu gante")
_register(_LIST, "ನನ್ನ ರಿಮೈಂಡರ್‌ಗಳನ್ನು ತೋರಿಸು|ನನ್ನ ರಿಮೈಂಡರ್ಗಳನ್ನು ತೋರಿಸು|ನನ್ನ ಜ್ಞಾಪನೆಗಳನ್ನು ತೋರಿಸು|ನನ್ನ reminders ತೋರಿಸು|ನನ್ನ ರಿಮೈಂಡರ್ ಪಟ್ಟಿ ತೋರಿಸು|nanna reminders torisu|nanna reminders thorisu|nanna reminders toorisu|nanna reminder list torisu")
_register(_HISTORY, "ನನ್ನ ರಿಮೈಂಡರ್ ಇತಿಹಾಸ ತೋರಿಸು|ನನ್ನ reminder history ತೋರಿಸು|ನನ್ನ reminder status ಏನು|ನನ್ನ ಜ್ಞಾಪನೆಗಳ ಇತಿಹಾಸ ತೋರಿಸು|reminder history torisu|nanna reminder history torisu|nanna reminder status enu")

_NUMBERS = {
    value: n for n, spellings in enumerate((
        "", "ಒಂದು ondu", "ಎರಡು eradu", "ಮೂರು mooru", "ನಾಲ್ಕು naalku",
        "ಐದು aidu aydu", "ಆರು aaru", "ಏಳು elu", "ಎಂಟು entu", "ಒಂಬತ್ತು ombattu",
        "ಹತ್ತು hattu"), start=0) for value in spellings.split()
}
_HOURS = {"ಗಂಟೆ", "ಗಂಟೆಯ", "ಗಂಟೆಗಳ", "gante", "ganteya", "hour", "hours"}
_MINUTES = {"ನಿಮಿಷ", "ನಿಮಿಷದ", "ನಿಮಿಷಗಳ", "nimisha", "nimishada", "nimsha", "minute", "minutes", "min", "mins"}


def _alternatives(values):
    return "(?:" + "|".join(re.escape(item) for item in sorted(values, key=lambda s: (-len(s), s))) + ")"


# Bound personal reminder subjects so that a conditional, a quote, a second
# intent or a reference to a recipient is never interpreted as a local write.
# Match using a comparison key, then use the ORIGINAL matched text as payload.
_ACTIVITIES = {
    "ನೀರು ಕುಡಿಯಲು", "ನೀರು ಕುಡಿ", "neeru kudiyalu", "neeru kudi", "drink water",
    "ವಿಶ್ರಾಂತಿ ತೆಗೆದುಕೊಳ್ಳಲು", "ವಿರಾಮ ತೆಗೆದುಕೊಳ್ಳಲು", "take a break", "rest",
    "ಓದಲು", "odalu", "study", "read", "stretch", "ವ್ಯಾಯಾಮ ಮಾಡಲು",
}
_PERSONAL = re.compile(
    r"(?:ನನಗೆ|nanage|nange) +(?P<number>[0-9೦-೯]{1,5}|" + _alternatives(_NUMBERS) + r") +"
    + r"(?P<unit>" + _alternatives(_MINUTES | _HOURS) + r") +"
    + r"(?:ನಂತರ|ಆದ್ಮೇಲೆ|ಆಮೇಲೆ|aadmele|admele|nantara|aamele) +"
    + r"(?P<subject>.+?) +(?:ನೆನಪಿಸು|ನೆನಪಿಸಿ|nenapisu|nenapisi|remind +(?:ಮಾಡು|ಮಾಡಿ|maadu|madu))"
    + r"[.!]?", re.IGNORECASE,
)


def parse_localized_command(text: str) -> LocalizedCommand | None:
    """Return an allowlisted English command, or None without changing the input."""
    if not text or len(text) > 512 or any(not ch.isprintable() and ch != "\u200c" for ch in text):
        return None
    text = text.strip()
    # Read-only questions accept terminal punctuation; don't strip a question
    # mark from the imperative grammar (a question does not authorize a write).
    read = _READ.get(_key(text.rstrip(".?!।")))
    if read is not None:
        return read
    match = _PERSONAL.fullmatch(text)
    if not match or _key(match["subject"]) not in _ACTIVITIES:
        return None
    token = match["number"].casefold()
    number = int(token) if token.isdecimal() else _NUMBERS[token]
    delay = number * (60 if match["unit"].casefold() in _HOURS else 1)
    # Upstream's normalized delay grammar accepts at most 5 digits, in minutes.
    if not 1 <= delay <= 99999:
        return None
    return LocalizedCommand("reminder_create", f"remind me to {match['subject']} in {delay} minutes")
