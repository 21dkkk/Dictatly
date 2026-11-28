"""
Speech-to-Text Transcription Engine using Faster-Whisper.
Supports CUDA acceleration on NVIDIA RTX GPUs and CPU int8 fallback.
Handles both real-time mic buffers (including multi-language VAD chunking) and batch file transcription.
"""

import os
import sys
import time
import threading
from pathlib import Path
from typing import Optional, List, Dict, Callable, Set, Tuple
import numpy as np


_KNOWN_HALLUCINATIONS = {
    "продолжение следует", "редактор субтитров", "субтитры сделал",
    "субтитры", "спасибо за просмотр", "thank you for watching",
    "subtitles by", "translated by", "subscribe", "подпишитесь на канал",
    "dziękuję za uwagę", "napisy stworzone przez", "subskrybuj",
    "дякую за перегляд", "підписуйтесь", "субтитри зробив",
}


def _clean_asr_output(result: str) -> str:
    """Filter out punctuation-only strings and known Whisper silence hallucinations."""
    if not result:
        return ""
    stripped = result.strip()
    if not stripped:
        return ""
    if not any(c.isalnum() for c in stripped):
        return ""
    if stripped.lower() in _KNOWN_HALLUCINATIONS:
        return ""
    return stripped


# Ensure NVIDIA DLL directories are discovered on Windows if installed via pip
def setup_cuda_dll_path():
    if sys.platform == "win32":
        repo_venv_sp = Path(__file__).resolve().parent.parent.parent / "venv" / "Lib" / "site-packages"
        candidate_roots = [
            Path(sys.prefix) / "Lib" / "site-packages",
            Path(sys.base_prefix) / "Lib" / "site-packages",
            repo_venv_sp,
        ]
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            candidate_roots.append(Path(local_app) / "Programs" / "Python" / "Python312" / "Lib" / "site-packages")
            candidate_roots.append(Path(local_app) / "Dictatly" / "venv" / "Lib" / "site-packages")

        try:
            import site
            for sp in site.getsitepackages():
                candidate_roots.append(Path(sp))
        except Exception:
            pass

        for root in candidate_roots:
            for sub in ["nvidia/cublas/bin", "nvidia/cudnn/bin", "nvidia/cuda_nvrtc/bin", "ctranslate2"]:
                p = root / sub
                if p.exists():
                    try:
                        os.add_dll_directory(str(p))
                    except Exception:
                        pass
                    if str(p) not in os.environ.get("PATH", ""):
                        os.environ["PATH"] = str(p) + os.pathsep + os.environ.get("PATH", "")


setup_cuda_dll_path()


def get_model_cache_dir(model_size: str = "") -> str:
    """Return model cache dir, checking bundled models alongside application and cached models first."""
    base_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent.parent
    bundled = base_dir / "models"
    if bundled.exists():
        if model_size:
            safe = model_size.replace("/", "--").replace(" ", "-")
            if any(bundled.glob(f"*{safe}*")):
                return str(bundled)
        elif any(bundled.iterdir()):
            return str(bundled)

    raw_candidates = [
        Path.home() / ".cache" / "dictatly" / "models",
        Path.home() / ".cache" / "superdictate" / "models",
        Path.home() / ".cache" / "huggingface" / "hub",
    ]
    user_prof = os.environ.get("USERPROFILE")
    if user_prof:
        up = Path(user_prof)
        raw_candidates.extend([
            up / ".cache" / "dictatly" / "models",
            up / ".cache" / "superdictate" / "models",
            up / ".cache" / "huggingface" / "hub",
        ])

    candidates = []
    seen = set()
    for c in raw_candidates:
        try:
            resolved = c.resolve()
            if resolved not in seen:
                seen.add(resolved)
                candidates.append(c)
        except Exception:
            candidates.append(c)

    if model_size:
        patterns = [model_size.replace("/", "--").replace(" ", "-")]
        try:
            from faster_whisper.utils import _MODELS
            if model_size in _MODELS:
                patterns.append(_MODELS[model_size].replace("/", "--").replace(" ", "-"))
        except Exception:
            pass

        for cand in candidates:
            if cand.exists():
                for pat in patterns:
                    try:
                        for entry in cand.glob(f"*{pat}*"):
                            if entry.is_dir():
                                if any(entry.rglob("*.bin")) or any(entry.rglob("*.safetensors")):
                                    return str(cand)
                    except Exception:
                        pass

    primary = Path.home() / ".cache" / "dictatly" / "models"
    primary.mkdir(parents=True, exist_ok=True)
    return str(primary)


def resolve_local_model_path(model_size: str) -> Optional[str]:
    """Resolve direct snapshot directory containing model.bin if already cached locally."""
    cache_dir = get_model_cache_dir(model_size)
    p_cache = Path(cache_dir)
    if not p_cache.exists():
        return None

    patterns = [model_size.replace("/", "--").replace(" ", "-")]
    try:
        from faster_whisper.utils import _MODELS
        if model_size in _MODELS:
            patterns.append(_MODELS[model_size].replace("/", "--").replace(" ", "-"))
    except Exception:
        pass

    for pat in patterns:
        for entry in p_cache.glob(f"*{pat}*"):
            if entry.is_dir():
                if (entry / "model.bin").exists():
                    return str(entry)
                snapshots = entry / "snapshots"
                if snapshots.exists() and snapshots.is_dir():
                    for snap in snapshots.iterdir():
                        if snap.is_dir() and (snap / "model.bin").exists():
                            return str(snap)
    return None


class SpeechTranscriber:
    def __init__(self, model_size: str = "large-v3-turbo", device_pref: str = "auto"):
        self.model_size = model_size
        self.device_pref = device_pref
        self._model = None
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self.active_device = "cpu"
        self.active_compute_type = "int8"
        self.is_loading = False
        self.last_detected_language: str = ""
        self.last_file_duration: float = 0.0

    def reload_config(self, model_size: str, device_pref: str):
        """Thread-safely swap model configuration and reload in background."""
        with self._infer_lock:
            self.model_size = model_size
            self.device_pref = device_pref
            self._model = None
        threading.Thread(target=self.load_model, daemon=True).start()

    def load_model(self):
        """Loads or reloads the Whisper model with appropriate compute device."""
        with self._lock:
            if self._model is not None:
                return

            self.is_loading = True
            try:
                import ctranslate2
                from faster_whisper import WhisperModel

                use_cuda = False
                if self.device_pref in ("auto", "cuda"):
                    try:
                        supported = ctranslate2.get_supported_compute_types("cuda")
                        if supported and len(supported) > 0:
                            import ctypes
                            try:
                                ctypes.CDLL("cublas64_12.dll")
                                ctypes.CDLL("cublasLt64_12.dll")
                                use_cuda = True
                            except Exception:
                                print("[ASR] cublas64_12.dll / cublasLt64_12.dll not loadable, falling back to CPU.")
                                use_cuda = False
                    except Exception:
                        use_cuda = False

                if use_cuda:
                    self.active_device = "cuda"
                    self.active_compute_type = "float16"
                else:
                    self.active_device = "cpu"
                    self.active_compute_type = "int8"

                print(f"[ASR] Loading WhisperModel({self.model_size}) on {self.active_device} ({self.active_compute_type})...")
                start_t = time.time()
                threads = min(4, os.cpu_count() or 4)

                direct_path = resolve_local_model_path(self.model_size)
                model_target = direct_path if direct_path else self.model_size
                cache_root = None if direct_path else get_model_cache_dir(self.model_size)

                self._model = WhisperModel(
                    model_target,
                    device=self.active_device,
                    compute_type=self.active_compute_type,
                    cpu_threads=threads,
                    download_root=cache_root
                )
                print(f"[ASR] Model loaded in {time.time() - start_t:.2f}s.")
            except Exception as e:
                print(f"[ASR] Failed to load on {self.active_device}: {e}. Falling back to CPU.")
                try:
                    from faster_whisper import WhisperModel
                    self.active_device = "cpu"
                    self.active_compute_type = "int8"
                    threads = min(4, os.cpu_count() or 4)
                    direct_path = resolve_local_model_path(self.model_size)
                    model_target = direct_path if direct_path else self.model_size
                    cache_root = None if direct_path else get_model_cache_dir(self.model_size)

                    self._model = WhisperModel(
                        model_target,
                        device="cpu",
                        compute_type="int8",
                        cpu_threads=threads,
                        download_root=cache_root
                    )
                except Exception as ex:
                    print(f"[ASR] Fatal error loading model: {ex}")
            finally:
                self.is_loading = False

    @staticmethod
    def _pick_allowed_language(all_probs: Optional[List[Tuple[str, float]]], allowed_set: Set[str]) -> Optional[str]:
        if not all_probs or not allowed_set:
            return None
        for code, _prob in all_probs:
            if code in allowed_set:
                return code
        return None

    @staticmethod
    def _decode_segments(segments) -> Tuple[str, float]:
        segs = list(segments)
        text = _clean_asr_output(" ".join(s.text.strip() for s in segs if s.text and s.text.strip()))
        avg_lp = (sum(float(getattr(s, "avg_logprob", -0.2)) for s in segs) / len(segs)) if segs else -10.0
        return text, avg_lp

    def _transcribe_chunk(
        self,
        chunk: np.ndarray,
        lang: Optional[str],
        allowed_set: Set[str],
        vad_filter: bool = False,
        beam_size: int = 5,
    ) -> Tuple[str, str]:
        """Transcribe a single audio array, disambiguating uncertain Slavic auto-detect via top-2 avg_logprob."""
        vad_params = dict(min_silence_duration_ms=500) if vad_filter else None
        segments, info = self._model.transcribe(
            chunk,
            language=lang,
            beam_size=beam_size,
            vad_filter=vad_filter,
            vad_parameters=vad_params,
            condition_on_previous_text=False,
        )

        # segments is a lazy generator: check detected language before consuming decoder tokens
        detected = str(getattr(info, "language", "") or "")
        det_prob = float(getattr(info, "language_probability", 1.0))
        all_probs = getattr(info, "all_language_probs", None) or []

        if lang is None and allowed_set:
            allowed_candidates = [(c, p) for c, p in all_probs if c in allowed_set]
            if detected not in allowed_set:
                if allowed_candidates:
                    c1, p1 = allowed_candidates[0]
                    if len(allowed_candidates) >= 2 and p1 < 0.65:
                        c2 = allowed_candidates[1][0]
                        s1, _ = self._model.transcribe(chunk, language=c1, beam_size=beam_size, vad_filter=vad_filter, vad_parameters=vad_params, condition_on_previous_text=False)
                        t1, lp1 = self._decode_segments(s1)
                        s2, _ = self._model.transcribe(chunk, language=c2, beam_size=beam_size, vad_filter=vad_filter, vad_parameters=vad_params, condition_on_previous_text=False)
                        t2, lp2 = self._decode_segments(s2)
                        if t2 and (not t1 or lp2 > lp1):
                            return t2, c2
                        return t1, c1
                    segments, info = self._model.transcribe(
                        chunk,
                        language=c1,
                        beam_size=beam_size,
                        vad_filter=vad_filter,
                        vad_parameters=vad_params,
                        condition_on_previous_text=False,
                    )
                    detected = c1
                text1, _ = self._decode_segments(segments)
                return text1, detected

            # If acoustic detector is uncertain (<0.78) among allowed languages, score top-2 by avg_logprob
            if det_prob < 0.78 and len(allowed_candidates) >= 2:
                c1 = detected
                c2 = next((c for c, _p in allowed_candidates if c != c1), None)
                text1, lp1 = self._decode_segments(segments)
                if c2:
                    s2, _ = self._model.transcribe(
                        chunk,
                        language=c2,
                        beam_size=beam_size,
                        vad_filter=vad_filter,
                        vad_parameters=vad_params,
                        condition_on_previous_text=False,
                    )
                    text2, lp2 = self._decode_segments(s2)
                    if text2 and (not text1 or lp2 > lp1):
                        return text2, c2
                return text1, c1

        text, _ = self._decode_segments(segments)
        return text, detected

    def _run_audio_inference(
        self,
        audio: np.ndarray,
        rms_energy: float,
        lang: Optional[str],
        allowed_set: Set[str],
        beam_size: int = 5,
    ) -> str:
        """Execute single-language or VAD-segmented multi-language transcription."""
        if lang is not None:
            text, detected = self._transcribe_chunk(audio, lang, allowed_set, vad_filter=True, beam_size=beam_size)
            if not text and rms_energy >= 0.004:
                text, detected = self._transcribe_chunk(audio, lang, allowed_set, vad_filter=False, beam_size=min(3, beam_size))
            self.last_detected_language = detected if text else ""
            return text

        # Multi-language auto mode: split by natural pauses so each phrase detects its own language
        from faster_whisper.vad import get_speech_timestamps, VadOptions
        speech_chunks = get_speech_timestamps(
            audio,
            VadOptions(
                min_silence_duration_ms=550,
                speech_pad_ms=250,
                min_speech_duration_ms=200,
                max_speech_duration_s=28.0,
            ),
        )
        chunks = [audio[s["start"]:s["end"]] for s in speech_chunks if (s["end"] - s["start"]) >= 1600]

        if not chunks:
            if rms_energy >= 0.004:
                chunks = [audio]
            else:
                self.last_detected_language = ""
                return ""

        collected_parts: List[str] = []
        detected_langs: List[str] = []
        for chunk in chunks:
            part_text, det_lang = self._transcribe_chunk(chunk, None, allowed_set, vad_filter=False, beam_size=beam_size)
            if part_text:
                collected_parts.append(part_text)
                if det_lang and det_lang not in detected_langs:
                    detected_langs.append(det_lang)

        self.last_detected_language = "+".join(detected_langs)
        return _clean_asr_output(" ".join(collected_parts))

    def transcribe_audio(
        self,
        audio: np.ndarray,
        language: Optional[str] = None,
        allowed_languages: Optional[List[str]] = None,
    ) -> str:
        """
        Transcribes 16kHz float32 audio numpy array.
        language: None/'auto', or explicit ISO code ('ru', 'en', 'pl', 'uk', ...).
        allowed_languages: optional pool constraining auto-detection (e.g. ['ru', 'en', 'pl', 'uk']).
        """
        self.last_detected_language = ""
        if audio is None or len(audio) == 0:
            return ""

        # Check RMS energy before loading model to avoid hallucinations on background silence
        rms_energy = float(np.sqrt(np.mean(np.square(audio))))
        if rms_energy < 0.002:
            return ""

        lang = None if (not language or language == "auto") else language
        allowed_set = {c.strip().lower() for c in (allowed_languages or []) if c and c.strip()}
        if lang is None and len(allowed_set) == 1:
            lang = next(iter(allowed_set))

        with self._infer_lock:
            if self._model is None:
                self.load_model()

            if self._model is None:
                return ""

            try:
                return self._run_audio_inference(audio, rms_energy, lang, allowed_set, beam_size=5)
            except Exception as e:
                print(f"[ASR] Transcription error on {self.active_device}: {e}")
                if self.active_device == "cuda":
                    print("[ASR] Automatic fallback: retrying transcription on CPU int8...")
                    self._model = None
                    try:
                        self.active_device = "cpu"
                        self.active_compute_type = "int8"
                        threads = min(4, os.cpu_count() or 4)
                        from faster_whisper import WhisperModel
                        direct_path = resolve_local_model_path(self.model_size)
                        model_target = direct_path if direct_path else self.model_size
                        cache_root = None if direct_path else get_model_cache_dir(self.model_size)

                        self._model = WhisperModel(
                            model_target,
                            device="cpu",
                            compute_type="int8",
                            cpu_threads=threads,
                            download_root=cache_root
                        )
                        return self._run_audio_inference(audio, rms_energy, lang, allowed_set, beam_size=3)
                    except Exception as ex:
                        print(f"[ASR] CPU fallback failed: {ex}")
                return ""

    def transcribe_file(
        self,
        file_path: str,
        language: Optional[str] = None,
        on_progress: Optional[Callable[[float], None]] = None,
        allowed_languages: Optional[List[str]] = None,
    ) -> str:
        """Transcribe an audio file from disk (.mp3, .wav, .m4a, etc.)."""
        self.last_detected_language = ""
        self.last_file_duration = 0.0

        lang = None if (not language or language == "auto") else language
        allowed_set = {c.strip().lower() for c in (allowed_languages or []) if c and c.strip()}
        if lang is None and len(allowed_set) == 1:
            lang = next(iter(allowed_set))

        with self._infer_lock:
            if self._model is None:
                self.load_model()

            if self._model is None:
                return ""

            try:
                segments, info = self._model.transcribe(
                    file_path,
                    language=lang,
                    beam_size=5,
                    multilingual=(lang is None),
                    vad_filter=True,
                )

                detected = str(getattr(info, "language", "") or "")
                if lang is None and allowed_set and detected not in allowed_set:
                    best_lang = self._pick_allowed_language(getattr(info, "all_language_probs", None), allowed_set)
                    if best_lang:
                        detected = best_lang
                        segments, info = self._model.transcribe(
                            file_path,
                            language=best_lang,
                            beam_size=5,
                            vad_filter=True,
                        )

                total_duration = info.duration if info and info.duration else 1.0
                self.last_file_duration = float(info.duration or 0.0) if info else 0.0
                self.last_detected_language = detected

                collected = []
                for seg in segments:
                    if seg.text and seg.text.strip():
                        collected.append(seg.text.strip())
                    if on_progress:
                        prog = min(1.0, seg.end / total_duration)
                        on_progress(prog)

                return _clean_asr_output(" ".join(collected))
            except Exception as e:
                print(f"[ASR] File transcription error: {e}")
                return ""
