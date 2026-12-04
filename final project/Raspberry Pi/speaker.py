"""Read recognised words aloud through a speaker (e.g. a USB speaker on a Raspberry Pi)
with Piper, an offline neural text-to-speech engine (`pip install piper-tts`).

say() only queues the text and returns, so the caller (the upload thread) never waits
for audio. A background thread synthesises each text with the voice (loaded once) and
plays it:
  Linux / Pi  aplay, raw 16-bit PCM on stdin; `device` picks the card (see `aplay -L`)
  macOS       afplay on a temporary WAV file
  Windows     winsound
If signs come faster than they can be spoken, only the newest `max_queue` texts are kept,
so the voice doesn't fall further and further behind the signer.
"""

from __future__ import annotations

import io
import os
import platform
import shutil
import subprocess
import tempfile
import threading
import urllib.request
import wave
from collections import deque
from pathlib import Path
from typing import Callable

MODELS_DIR = Path(__file__).resolve().parent / "models"
DEFAULT_VOICE = "en_US-lessac-medium"
VOICE_URL = ("https://huggingface.co/rhasspy/piper-voices/resolve/main/"
             "{family}/{lang}/{name}/{quality}/{voice}{ext}")


def ensure_voice(voice: str, models_dir: Path = MODELS_DIR) -> Path:
    """voice: a Piper voice name like en_US-lessac-medium (downloaded into models/ the
    first time, ~60 MB for "medium"), or the path of a .onnx voice file."""
    if voice.endswith(".onnx"):
        path = Path(voice)
        if not path.exists():
            raise FileNotFoundError(f"voice file not found: {path}")
        return path
    parts = voice.split("-")
    if len(parts) != 3:
        raise ValueError(f"voice must look like en_US-lessac-medium or end in .onnx, got {voice!r}")
    lang, name, quality = parts
    for ext in (".onnx", ".onnx.json"):
        dst = models_dir / f"{voice}{ext}"
        if dst.exists():
            continue
        models_dir.mkdir(parents=True, exist_ok=True)
        url = VOICE_URL.format(family=lang.split("_")[0], lang=lang, name=name,
                               quality=quality, voice=voice, ext=ext)
        print(f"downloading {url} ...", flush=True)
        tmp = dst.with_name(dst.name + ".part")
        urllib.request.urlretrieve(url, tmp)
        tmp.replace(dst)
    return models_dir / f"{voice}.onnx"


def spoken_text(label: str) -> str:
    """Server labels -> something that sounds right: "he / she / it" -> "he or she or it",
    "call (on phone)" -> "call on phone"."""
    return " ".join(label.replace("/", " or ").replace("(", " ").replace(")", " ").split())


def _wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def make_player(device: str | None = None) -> Callable[[bytes, int], None]:
    """Returns play(pcm_int16_mono, sample_rate), which blocks until the sound has played."""
    system = platform.system()
    if system == "Linux":
        if not shutil.which("aplay"):
            raise RuntimeError("aplay not found (sudo apt install alsa-utils)")
        cmd = ["aplay", "-q", "-t", "raw", "-f", "S16_LE", "-c", "1"]
        if device:
            cmd += ["-D", device]

        def play(pcm: bytes, rate: int):
            subprocess.run(cmd + ["-r", str(rate), "-"], input=pcm, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        return play

    if device:
        print(f"[speaker] --audio-device only works on Linux; using the default output on {system}")
    if system == "Darwin":
        def play(pcm: bytes, rate: int):
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                f.write(_wav(pcm, rate))
            try:
                subprocess.run(["afplay", f.name], check=True, stderr=subprocess.PIPE)
            finally:
                os.unlink(f.name)
        return play
    if system == "Windows":
        import winsound

        def play(pcm: bytes, rate: int):
            winsound.PlaySound(_wav(pcm, rate), winsound.SND_MEMORY)
        return play
    raise RuntimeError(f"no audio player for {system}")


def _describe(e: Exception) -> str:
    if isinstance(e, subprocess.CalledProcessError) and e.stderr:
        return f"{e.cmd[0]}: {e.stderr.decode(errors='replace').strip()}"
    return f"{type(e).__name__}: {e}"


class Speaker(threading.Thread):
    def __init__(self, voice: str = DEFAULT_VOICE, device: str | None = None,
                 rate: float = 1.0, max_queue: int = 3,
                 player: Callable[[bytes, int], None] | None = None):
        """Loads the voice right away (1-2 s on a Pi), so a missing package, voice or audio
        player is reported at startup instead of at the first word.
        rate: speaking speed, 1.0 = the voice's normal speed, 1.3 = 30 % faster."""
        super().__init__(daemon=True)
        try:
            from piper_tts import PiperVoice, SynthesisConfig     # piper-tts >= 1.9
        except ImportError:
            try:
                from piper import PiperVoice, SynthesisConfig     # piper-tts 1.3 - 1.8
            except ImportError:
                raise RuntimeError("Piper is not installed: pip install 'piper-tts>=1.3'") from None
        if rate <= 0:
            raise ValueError("speaking rate must be > 0")
        self.voice = PiperVoice.load(str(ensure_voice(voice)))
        self.syn = SynthesisConfig(length_scale=self.voice.config.length_scale / rate)
        self._play = player or make_player(device)
        self._queue: deque[str] = deque(maxlen=max_queue)
        self._cv = threading.Condition()
        self._stopping = False
        self.spoken = 0
        self.dropped = 0
        self.error = ""

    def say(self, text: str):
        """Queue text to be spoken; returns immediately."""
        text = spoken_text(text)
        if not text:
            return
        with self._cv:
            if len(self._queue) == self._queue.maxlen:
                self.dropped += 1
            self._queue.append(text)
            self._cv.notify()

    def close(self, timeout: float = 30.0):
        """Speak whatever is still queued, then stop."""
        with self._cv:
            self._stopping = True
            self._cv.notify()
        if self.is_alive():
            self.join(timeout)

    def run(self):
        while True:
            with self._cv:
                while not self._queue and not self._stopping:
                    self._cv.wait()
                if not self._queue:
                    return
                text = self._queue.popleft()
            try:
                pcm = b"".join(c.audio_int16_bytes for c in self.voice.synthesize(text, self.syn))
                self._play(pcm, self.voice.config.sample_rate)
                self.spoken += 1
            except Exception as e:    # keep going: one bad word must not silence the rest
                msg = _describe(e)
                if msg != self.error:
                    print(f"[speaker] {msg}", flush=True)
                self.error = msg
