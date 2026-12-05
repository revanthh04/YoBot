"""Bounded model selection with provider-specific credentials and owner diagnostics."""
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from hashlib import sha256
import logging
import math
import os
import re
from threading import RLock
from time import monotonic

logger = logging.getLogger("YoBotAI.providers")
PROVIDERS = ("gemini", "openai", "xai")
LABEL = {"gemini": "Gemini", "openai": "OpenAI", "xai": "Grok (xAI)"}
KEY = {"gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY", "xai": "XAI_API_KEY"}
DEFAULTS = {"gemini": ("gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.1-flash-lite"),
            "openai": ("gpt-4o-mini",), "xai": ("grok-4.3",)}
AUDIO = {"openai": ("gpt-4o-mini-transcribe",), "xai": ("grok-voice-transcribe-2.0",)}
ENDPOINT = {"openai": "https://api.openai.com/v1", "xai": "https://api.x.ai/v1"}


class ProvidersUnavailable(Exception):
    def __init__(self, reasons=()):
        super().__init__("The configured AI services could not answer this request.")
        self.reasons = frozenset(reasons)


class UnsafeToReplay(Exception):
    """A tool has already run. Replaying on another model could repeat an action."""


@dataclass(frozen=True)
class Problem:
    kind: str
    advice: str
    seconds: float = 0
    provider_wide: bool = False
    reason: str = ""


class _Health:
    """Only operator-safe categories and key fingerprints enter diagnostics."""
    def __init__(self):
        self.lock = RLock()
        self.keys = {}
        self.problems = {}
        self.success = set()
        self.announced = {}


_state = _Health()


def _key(provider):
    return os.getenv(KEY[provider], "").strip()


def _refresh(provider):
    key = _key(provider)
    fingerprint = sha256(key.encode()).digest()
    with _state.lock:
        if _state.keys.get(provider) != fingerprint:
            _state.keys[provider] = fingerprint
            _state.problems = {k: v for k, v in _state.problems.items() if k[0] != provider}
            _state.success.discard(provider)
    return key


def models(provider, capability):
    prefix = provider.upper()
    raw = os.getenv(f"{prefix}_{capability.upper()}_MODELS")
    if raw is None and (capability != "audio" or provider == "gemini"):
        raw = os.getenv(f"{prefix}_MODELS")
    if raw is None:
        return AUDIO.get(provider, DEFAULTS[provider]) if capability == "audio" else DEFAULTS[provider]
    # A bounded, explicit list keeps one request from generating unbounded traffic.
    return tuple(dict.fromkeys(m for entry in raw.split(",")
                               if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", m := entry.strip())))[:4]


@lru_cache(maxsize=3)
def _client(provider, key):
    from openai import OpenAI
    options = {"api_key": key, "base_url": ENDPOINT[provider], "max_retries": 0, "timeout": 12.0}
    if provider == "xai":
        options.update(organization="", project="")
    return OpenAI(**options)


def _retry_after(exc, default):
    headers = getattr(getattr(exc, "response", None), "headers", {}) or {}
    for name, divisor in (("retry-after-ms", 1000), ("retry-after", 1)):
        value = headers.get(name)
        if value is None:
            continue
        try:
            delay = float(value) / divisor
        except (TypeError, ValueError):
            try:
                delay = (parsedate_to_datetime(str(value)) - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                continue
        if math.isfinite(delay) and delay >= 0:
            return max(1.0, delay)
    return default


def _problem(exc):
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    details = getattr(exc, "details", None) or getattr(exc, "body", None) or {}
    error = details.get("error", details) if isinstance(details, dict) else {}
    if not isinstance(error, dict):
        error = {}
    reasons = [error.get("status"), error.get("code"), getattr(exc, "code", None), getattr(exc, "type", None)]
    reasons.extend(item.get("reason") for item in (error.get("details") or []) if isinstance(item, dict))
    reasons = {s.upper() for s in reasons if isinstance(s, str)}
    if code == 401 or reasons & {"UNAUTHENTICATED", "INVALID_API_KEY", "INCORRECT_API_KEY_PROVIDED",
                                 "API_KEY_INVALID", "API_KEY_EXPIRED"}:
        return Problem("credential", "Credentials rejected. Check the deployed API key.", 900, True,
                       "API_KEY_INVALID" if "API_KEY_INVALID" in reasons else "CREDENTIAL_REJECTED")
    if code == 402 or reasons & {"INSUFFICIENT_QUOTA", "CREDIT_BALANCE_EXHAUSTED", "BILLING_DISABLED",
                                 "BILLING_HARD_LIMIT_REACHED"}:
        return Problem("quota", "Account quota or credits unavailable. Check usage and billing.",
                       _retry_after(exc, 900), True)
    if code == 429 or reasons & {"RESOURCE_EXHAUSTED", "RATE_LIMIT_EXCEEDED"}:
        return Problem("rate_limit", "Rate limit reached. Check quota or wait for the limit to reset.",
                       _retry_after(exc, 30))
    if "FAILED_PRECONDITION" in reasons:
        # Classify known explanations without printing or retaining the original response.
        message = str(error.get("message", "")).lower()
        advice = "Check the project status and access requirements in the provider dashboard."
        if "location is not supported" in message or "unsupported region" in message:
            advice = "The provider reports a location restriction. Check the service region for the project."
        elif "verif" in message and ("account" in message or "project" in message):
            advice = "The provider requests verification. Open the project dashboard to see the required step."
        return Problem("access", advice, 300, True, "FAILED_PRECONDITION")
    if code == 403 or reasons & {"PERMISSION_DENIED", "SERVICE_DISABLED", "API_KEY_SERVICE_BLOCKED",
                                 "API_KEY_HTTP_REFERRER_BLOCKED", "API_KEY_IP_ADDRESS_BLOCKED"}:
        return Problem("access", "Access denied. Check project permissions and API key restrictions.", 300, True)
    if code == 404 or reasons & {"NOT_FOUND", "MODEL_NOT_FOUND"}:
        return Problem("model", "Configured model unavailable. Check the model list in Render.", 300)
    if code in (400, 413, 415, 422):
        return Problem("input", "The provider rejected the request format or a model option.")
    if code in (408, 500, 502, 503, 504) or isinstance(exc, (TimeoutError, ConnectionError)) or (
            type(exc).__name__ in {"APIConnectionError", "APITimeoutError", "ConnectTimeout", "ReadTimeout"}):
        return Problem("transient", "The provider is temporarily unavailable. YoBot will retry later.",
                       _retry_after(exc, 15))
    return Problem("unknown", "The request failed. Use /models test to check the provider.")


def _block(provider, model, capability):
    with _state.lock:
        for scope in ((provider, None, None), (provider, model, capability)):
            item = _state.problems.get(scope)
            if item and item[0] > monotonic():
                return item[1]
    return None


def _record(provider, model, capability, problem):
    with _state.lock:
        scope = (provider, model, capability)
        if problem is None:
            _state.success.add(provider)
            _state.problems.pop((provider, None, None), None)
            _state.problems.pop(scope, None)
            return
        if problem.provider_wide:
            scope = (provider, None, None)
        _state.problems[scope] = (monotonic() + problem.seconds, problem)
        logger.warning("Provider request failed (provider=%s, capability=%s, reason=%s)",
                       provider, capability, problem.reason or problem.kind)


def _attempt(provider, model, capability, key, gemini, compatible, validate):
    try:
        raw = gemini(model) if provider == "gemini" else compatible(provider, model, _client(provider, key))
    except UnsafeToReplay:
        raise
    except Exception as exc:
        return None, _problem(exc)
    try:
        if raw is None or isinstance(raw, str) and not raw.strip():
            raise ValueError()
        return validate(raw) if validate is not None else raw, None
    except UnsafeToReplay:
        raise
    except Exception:
        return None, Problem("invalid_response", "The provider returned an empty or unusable answer.")


def run(capability, gemini, compatible, *, validate=None, providers=None):
    """Try the first eligible model of each provider before their secondary models."""
    if capability not in {"text", "tools", "image", "audio"}:
        raise ValueError("Unsupported model capability")
    names = PROVIDERS if providers is None else tuple(dict.fromkeys(providers))
    choices = []
    reasons = set()
    for provider in names:
        if provider not in PROVIDERS:
            raise ValueError("Unknown provider")
        key = _refresh(provider)
        if not key:
            continue
        selection = models(provider, capability)
        if not selection:
            reasons.add("configuration")
        choices.append((provider, key, selection))
    for index in range(max((len(selection) for _, _, selection in choices), default=0)):
        for provider, key, selection in choices:
            if index >= len(selection):
                continue
            model = selection[index]
            problem = _block(provider, model, capability)
            if not problem:
                result, problem = _attempt(provider, model, capability, key, gemini, compatible, validate)
                _record(provider, model, capability, problem)
                if problem is None:
                    return result
            reasons.add(problem.kind)
    raise ProvidersUnavailable(reasons or {"missing"})


def _condition(provider):
    if not _refresh(provider):
        return "missing", f"Missing {KEY[provider]}. Set it in Render → Environment to enable this provider."
    problems = [p for (pname, _, _), (_, p) in _state.problems.items() if pname == provider]
    if problems:
        problem = next((p for p in problems if p.provider_wide), problems[-1])
        qualifier = "Last model error. " if not problem.provider_wide else ""
        return problem.kind, qualifier + problem.advice
    if not models(provider, "text"):
        return "configuration", "Check the configured text model list in Render."
    if provider in _state.success:
        return "ok", "Answered a model request."
    return "untested", "Key present. Awaiting a model request."


def status_text():
    with _state.lock:
        return "\n".join(f"{LABEL[p]} — {_condition(p)[1]}" for p in PROVIDERS)


def take_alert():
    """Read owner notices once per observed change, including recovery from an issue."""
    lines = []
    with _state.lock:
        for p in PROVIDERS:
            state, description = _condition(p)
            previous = _state.announced.get(p)
            if previous != (state, description):
                _state.announced[p] = (state, description)
                if state not in ("ok", "untested") or (state == "ok" and previous and previous[0] not in ("ok","untested")):
                    lines.append(f"{LABEL[p]} — {description}")
    return "\n".join(lines) or None


def probe(gemini):
    """Owner-triggered diagnostic. Send at most one small synthetic text request per configured provider."""
    def compatible(provider, model, client):
        result = client.chat.completions.create(model=model, messages=[{"role": "user", "content": "Reply OK."}])
        return result.choices[0].message.content

    for provider in PROVIDERS:
        key = _refresh(provider)
        selection = models(provider, "text")
        if not key or not selection:
            continue
        model = selection[0]
        if (problem := _block(provider, model, "text")) and problem.kind in ("quota", "rate_limit"):
            continue
        _, problem = _attempt(provider, model, "text", key, gemini, compatible, None)
        _record(provider, model, "text", problem)
    return status_text()


def transcribe_xai(client, model, filename, audio_bytes, mime_type):
    """xAI uses /stt instead of the OpenAI transcription resource."""
    result = client.post("/stt", cast_to=dict, body={"model": model}, files={"file": (filename, audio_bytes, mime_type)},
                         options={"headers": {"Content-Type": "multipart/form-data"}})
    return result["text"]
