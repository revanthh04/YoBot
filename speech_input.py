"""Bounded audio decoding and on-host recovery for short Telegram recordings."""
import hashlib
import io
import logging
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import wave

RATE = 16000
LOCAL_SECONDS = 45
MAX_INPUT_BYTES = 20 * 1024 * 1024
MODEL_FILE = "ggml-tiny-q5_1.bin"
MODEL_URL = ("https://huggingface.co/ggerganov/whisper.cpp/resolve/"
             "5359861c739e955e79d9a303bcbc70fb988958b1/" + MODEL_FILE)
MODEL_SIZE = 32152673
MODEL_HASH = "818710568da3ca15689e31a743197b520007872ff9576237bda97bd1b469c3d7"
_worker = threading.Lock()
log = logging.getLogger(__name__)


class SpeechUnavailable(Exception):
    """The transcription provider did not return spoken words."""


def short_pcm(data):
    """Return mono 16 kHz samples, or None if the entire clip exceeds the limit."""
    import imageio_ffmpeg
    if not data or len(data) > MAX_INPUT_BYTES:
        raise SpeechUnavailable("Send a shorter voice note or type your message.")
    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-threads", "1",
               "-protocol_whitelist", "pipe", "-format_whitelist", "ogg,wav,mp3,flac,aac,mov,matroska,webm,amr",
               "-i", "pipe:0", "-map", "0:a:0", "-t", str(LOCAL_SECONDS + 1), "-ac", "1",
               "-ar", str(RATE), "-f", "s16le", "pipe:1"]
    try:
        result = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=15, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SpeechUnavailable("I couldn’t decode that audio. Try a new voice note or send text.") from exc
    if not result.stdout:
        raise SpeechUnavailable("I didn’t find any audio. Try a new voice note or send text.")
    return result.stdout if len(result.stdout) <= LOCAL_SECONDS * RATE * 2 else None


def as_wav(pcm):
    out = io.BytesIO()
    with wave.open(out, "wb") as stream:
        stream.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)
    return out.getvalue()


def _model_path():
    import requests
    from platformdirs import user_cache_path
    directory = user_cache_path("yobot") / "voice"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / MODEL_FILE
    if target.is_file() and target.stat().st_size == MODEL_SIZE:
        with target.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == MODEL_HASH:
                return target
    temporary = None
    try:
        with requests.get(MODEL_URL, stream=True, timeout=(8, 25)) as response:
            response.raise_for_status()
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
                temporary = Path(f.name)
                digest = hashlib.sha256()
                for chunk in response.iter_content(131072):
                    if f.tell() + len(chunk) > MODEL_SIZE:
                        raise ValueError("Unexpected speech model size")
                    f.write(chunk)
                    digest.update(chunk)
                if f.tell() != MODEL_SIZE or digest.hexdigest() != MODEL_HASH:
                    raise ValueError("Speech model verification failed")
        os.replace(temporary, target)
        return target
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def local_transcript(data):
    """Run one short-lived CPU recognizer at a time and keep private audio in pipes."""
    if not _worker.acquire(blocking=False):
        raise SpeechUnavailable("Voice recognition is busy. Please send text or try again shortly.")
    try:
        pcm = short_pcm(data)
        if pcm is None:
            raise SpeechUnavailable(f"Please send a voice note up to {LOCAL_SECONDS} seconds or type your message.")
        command = [sys.executable, __file__, str(_model_path())]
        worker = subprocess.run(command, input=pcm, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                check=True, timeout=100,
                                env=dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1"))
        text = worker.stdout.decode().strip()
        if not text:
            raise SpeechUnavailable("I couldn’t make out the words. Try a short, clear recording or send text.")
        return text
    except SpeechUnavailable:
        raise
    except Exception as exc:
        log.warning("Local voice recovery unavailable (%s)", type(exc).__name__)
        raise SpeechUnavailable("Voice recognition is unavailable right now. Please send your message as text.") from exc
    finally:
        _worker.release()


def _recognize(model_path, pcm):
    import numpy as np
    from pywhispercpp.model import Model
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    if not len(samples) or np.abs(samples).max() < 0.003:
        return ""
    model = Model(model_path, n_threads=1, language="", context_params={"use_gpu": False, "flash_attn": True},
                  print_progress=False, print_realtime=False, print_timestamps=False)
    segments = model.transcribe(samples, extract_probability=True)
    if not segments or any(not math.isfinite(s.probability) or s.probability < 0.25 for s in segments):
        return ""
    return " ".join(s.text.strip() for s in segments if s.text.strip())[:4000]


if __name__ == "__main__":
    print(_recognize(sys.argv[1], sys.stdin.buffer.read(LOCAL_SECONDS * RATE * 2)))
