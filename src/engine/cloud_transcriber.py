"""
Free Cloud Speech-to-Text Client (Groq / OpenAI-compatible audio/transcriptions).
Zero local model weight on disk, fast LPU inference, and free-tier compatible.
"""

import io
import wave
from pathlib import Path
from typing import List, Optional, Set, Tuple

import httpx
import numpy as np


_LANGUAGE_NAME_TO_ISO = {
    "russian": "ru",
    "english": "en",
    "polish": "pl",
    "ukrainian": "uk",
    "belarusian": "be",
    "czech": "cs",
    "slovak": "sk",
    "german": "de",
    "french": "fr",
    "spanish": "es",
    "italian": "it",
    "portuguese": "pt",
    "dutch": "nl",
    "turkish": "tr",
}

# Close phonetic neighbors when Whisper auto-detect misses an allowed Slavic language
_SLAVIC_FALLBACK_MAP = {
    "be": "uk",
    "sk": "pl",
    "cs": "pl",
    "sl": "pl",
    "hr": "pl",
    "sr": "ru",
    "bg": "ru",
    "mk": "ru",
}


def normalize_language_code(raw_lang: str) -> str:
    """Normalize Whisper verbose_json language names or ISO codes to 2-letter lowercase ISO-639-1."""
    if not raw_lang:
        return ""
    val = raw_lang.strip().lower()
    return _LANGUAGE_NAME_TO_ISO.get(val, val[:2] if len(val) >= 2 else val)


def trim_silence_edges(audio: np.ndarray, sample_rate: int = 16000, threshold: float = 0.004, pad_sec: float = 0.25) -> np.ndarray:
    """Trim leading and trailing silence to reduce upload size without cutting speech."""
    if audio is None or len(audio) == 0:
        return np.empty(0, dtype=np.float32)
    active = np.flatnonzero(np.abs(audio) >= threshold)
    if len(active) == 0:
        return audio
    pad_samples = int(pad_sec * sample_rate)
    start = max(0, int(active[0]) - pad_samples)
    end = min(len(audio), int(active[-1]) + 1 + pad_samples)
    return audio[start:end]


def audio_to_wav_bytes(audio: np.ndarray, sample_rate: int = 16000) -> bytes:
    """Encode 1D float32 numpy audio array to in-memory 16-bit PCM WAV bytes."""
    clipped = np.clip(audio, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


class CloudTranscriber:
    MAX_UPLOAD_BYTES = 24 * 1024 * 1024  # 24 MB safe limit under Groq 25 MB free-tier cap

    def __init__(
        self,
        base_url: str = "https://api.groq.com/openai/v1",
        model: str = "whisper-large-v3",
        api_key: str = "",
        timeout: float = 15.0,
    ):
        self.base_url = (base_url or "https://api.groq.com/openai/v1").rstrip("/")
        self.model = model or "whisper-large-v3"
        self.api_key = api_key or ""
        self.timeout = timeout
        self.last_detected_language: str = ""
        self.last_file_duration: float = 0.0
        self.last_error: str = ""

    def configure(self, base_url: str, model: str, api_key: str):
        self.base_url = (base_url or "https://api.groq.com/openai/v1").rstrip("/")
        self.model = model or "whisper-large-v3"
        self.api_key = api_key or ""

    def is_configured(self) -> bool:
        return bool(self.api_key.strip() and self.base_url.strip())

    def test_connection(self) -> Tuple[bool, str]:
        """Verify Cloud ASR API key via lightweight GET /models (consumes 0 audio quota)."""
        if not self.api_key.strip():
            return False, "API key is empty"
        url = f"{self.base_url}/models"
        headers = {"Authorization": f"Bearer {self.api_key.strip()}"}
        try:
            with httpx.Client(timeout=8.0) as client:
                res = client.get(url, headers=headers)
                if res.status_code == 200:
                    return True, "OK"
                return False, f"HTTP {res.status_code}: {res.text[:120]}"
        except Exception as e:
            return False, str(e)

    def _post_transcription(
        self,
        filename: str,
        payload_bytes: bytes,
        content_type: str,
        language: Optional[str],
    ) -> Tuple[Optional[dict], str]:
        url = f"{self.base_url}/audio/transcriptions"
        headers = {"Authorization": f"Bearer {self.api_key.strip()}"}
        data = {
            "model": self.model,
            "response_format": "verbose_json",
            "temperature": "0",
        }
        if language:
            data["language"] = language

        files = {"file": (filename, payload_bytes, content_type)}
        try:
            with httpx.Client(timeout=self.timeout) as client:
                res = client.post(url, headers=headers, data=data, files=files)
                if res.status_code == 200:
                    return res.json(), ""
                return None, f"HTTP {res.status_code}: {res.text[:160]}"
        except Exception as e:
            return None, str(e)

    @staticmethod
    def _pick_constrained_fallback(detected: str, allowed_set: Set[str]) -> Optional[str]:
        if not allowed_set or not detected or detected in allowed_set:
            return None
        mapped = _SLAVIC_FALLBACK_MAP.get(detected)
        if mapped and mapped in allowed_set:
            return mapped
        return None

    def transcribe_audio(
        self,
        audio: np.ndarray,
        language: Optional[str] = None,
        allowed_languages: Optional[List[str]] = None,
    ) -> Optional[str]:
        """
        Transcribe 16kHz float32 audio via Cloud API.
        Returns recognized string (empty string on silence/hallucination),
        or None if network/API failed so caller can trigger local fallback.
        """
        self.last_detected_language = ""
        self.last_error = ""
        if audio is None or len(audio) == 0:
            return ""

        rms_energy = float(np.sqrt(np.mean(np.square(audio))))
        if rms_energy < 0.002:
            return ""

        if not self.is_configured():
            self.last_error = "Cloud ASR API key not configured"
            return None

        trimmed = trim_silence_edges(audio)
        wav_bytes = audio_to_wav_bytes(trimmed)

        lang = None if (not language or language == "auto") else language
        allowed_set = {c.strip().lower() for c in (allowed_languages or []) if c and c.strip()}
        if lang is None and len(allowed_set) == 1:
            lang = next(iter(allowed_set))

        data, err = self._post_transcription("dictation.wav", wav_bytes, "audio/wav", lang)
        if data is None:
            self.last_error = err
            print(f"[CloudASR] Request failed: {err}")
            return None

        detected = normalize_language_code(str(data.get("language", "") or lang or ""))
        if lang is None and allowed_set:
            fallback_lang = self._pick_constrained_fallback(detected, allowed_set)
            if fallback_lang:
                retry_data, retry_err = self._post_transcription("dictation.wav", wav_bytes, "audio/wav", fallback_lang)
                if retry_data is not None:
                    data = retry_data
                    detected = fallback_lang
                elif retry_err:
                    print(f"[CloudASR] Constrained retry failed: {retry_err}")

        text = str(data.get("text", "") or "").strip()
        self.last_detected_language = detected if text else ""
        return text

    def transcribe_file(
        self,
        file_path: str,
        language: Optional[str] = None,
        allowed_languages: Optional[List[str]] = None,
    ) -> Optional[str]:
        """Transcribe audio file via Cloud API if within size limit; returns None on fallback-eligible error."""
        self.last_detected_language = ""
        self.last_file_duration = 0.0
        self.last_error = ""

        if not self.is_configured():
            self.last_error = "Cloud ASR API key not configured"
            return None

        p = Path(file_path)
        if not p.exists() or p.stat().st_size > self.MAX_UPLOAD_BYTES:
            self.last_error = "File missing or exceeds 24 MB cloud upload limit"
            return None

        lang = None if (not language or language == "auto") else language
        allowed_set = {c.strip().lower() for c in (allowed_languages or []) if c and c.strip()}
        if lang is None and len(allowed_set) == 1:
            lang = next(iter(allowed_set))

        data, err = self._post_transcription(p.name, p.read_bytes(), "application/octet-stream", lang)
        if data is None:
            self.last_error = err
            print(f"[CloudASR] File request failed: {err}")
            return None

        self.last_file_duration = float(data.get("duration", 0.0) or 0.0)
        detected = normalize_language_code(str(data.get("language", "") or lang or ""))
        text = str(data.get("text", "") or "").strip()
        self.last_detected_language = detected if text else ""
        return text

