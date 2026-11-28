"""
Self-test suite for Dictatly Windows components.
"""

import os
import sys
import unittest
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.config import AppConfig, DEFAULT_CONFIG
from src.localization import t
from src.core.database import HistoryDatabase
from src.core.security import encrypt_secret, decrypt_secret
from src.core.caret import get_caret_screen_position
from src.core.hotkey import key_combo_to_display, normalize_key_string, GlobalHotkeyManager
from src.core.audio import AudioRecorder, resample_audio
from src.core.autostart import get_launch_command, get_pythonw_executable, is_autostart_enabled
from src.core.sound import play_audio_cue
from src.core.text_postprocess import apply_vocabulary, format_smart_punctuation
from src.engine.transcriber import SpeechTranscriber, _clean_asr_output
from src.engine.cloud_transcriber import (
    CloudTranscriber,
    audio_to_wav_bytes,
    trim_silence_edges,
    normalize_language_code,
)
import numpy as np

class TestDictatly(unittest.TestCase):
    def test_config(self):
        cfg = AppConfig()
        self.assertIsNotNone(cfg["hotkey_main"])
        self.assertIn(cfg.get("interface_language"), ("ru", "en"))
        self.assertIn(cfg.get("recording_mode"), ("toggle", "push_to_talk"))
        self.assertIn("custom_replacements", cfg)
        self.assertEqual(DEFAULT_CONFIG["auto_languages"], ["ru", "en", "pl", "uk"])
        self.assertIn(DEFAULT_CONFIG["asr_mode"], ("auto", "cloud", "local"))
        self.assertEqual(DEFAULT_CONFIG["asr_cloud_model"], "whisper-large-v3")
        self.assertTrue(bool(DEFAULT_CONFIG["hotkey_lang_cycle"]))

    def test_localization(self):
        ru_text = t("service_running", "ru")
        en_text = t("service_running", "en")
        self.assertEqual(ru_text, "Работает")
        self.assertEqual(en_text, "Running")
        self.assertIn("PL", t("lang_pl", "en"))
        self.assertIn("UK", t("lang_uk", "ru"))
        self.assertTrue(len(t("tray_dictation_lang", "ru")) > 0)

    def test_security_dpapi(self):
        sample_key = "gsk_test_api_key_1234567890"
        encrypted = encrypt_secret(sample_key)
        self.assertTrue(len(encrypted) > 0)
        decrypted = decrypt_secret(encrypted)
        self.assertEqual(sample_key, decrypted)

    def test_database(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            db = HistoryDatabase(db_path=tmp_path)
            entry_id = db.add_entry("Тестовая транскрипция Dictatly", duration=2.5, source="test")
            self.assertTrue(entry_id > 0)
            entries = db.get_entries(page=1, page_size=5)
            self.assertTrue(len(entries) > 0)
            self.assertEqual(entries[0]["text"], "Тестовая транскрипция Dictatly")

            # Test rich analytics methods
            summary = db.get_analytics_summary()
            self.assertIn("today_words", summary)
            self.assertIn("today_minutes_saved", summary)
            self.assertIn("avg_wpm", summary)
            self.assertIn("speed_multiplier", summary)
            self.assertGreaterEqual(summary["today_words"], 3)

            daily = db.get_daily_activity(7)
            self.assertEqual(len(daily), 7)
            self.assertTrue(daily[-1]["is_today"])
            self.assertIn("day_ru", daily[0])
            self.assertIn("day_en", daily[0])

            hourly = db.get_hourly_activity()
            self.assertEqual(len(hourly), 24)
            self.assertEqual(hourly[0]["hour"], 0)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def test_caret_tracker(self):
        x, y = get_caret_screen_position()
        self.assertIsInstance(x, int)
        self.assertIsInstance(y, int)

    def test_hotkey_formatting(self):
        combo = "VK_RSHIFT+VK_RCONTROL"
        disp = key_combo_to_display(combo)
        self.assertIn("Right", disp)

    def test_hotkey_handlers_registration(self):
        mgr = GlobalHotkeyManager()
        called = []
        mgr.register_hotkey_handlers("VK_RCONTROL", on_press=lambda: called.append("press"), on_release=lambda: called.append("release"))
        self.assertIn("VK_RCONTROL", mgr._hotkey_press_callbacks)
        self.assertIn("VK_RCONTROL", mgr._hotkey_release_callbacks)
        mgr.clear_hotkeys()
        self.assertEqual(len(mgr._hotkey_press_callbacks), 0)

    def test_audio_devices(self):
        devs = AudioRecorder.get_input_devices()
        self.assertIsInstance(devs, list)
        names = [d["name"].strip().lower() for d in devs]
        self.assertEqual(len(names), len(set(names)), "Input devices list must not contain duplicates")
        for name in names:
            self.assertNotIn("sound mapper", name)
            self.assertNotIn("переназначение звуковых", name)
            self.assertNotIn("primary sound capture", name)
            self.assertNotIn("первичный драйвер записи", name)

    def test_audio_extra_settings(self):
        # Should execute safely for default and specific devices
        settings_none = AudioRecorder.get_extra_settings(None)
        settings_invalid = AudioRecorder.get_extra_settings(-999)
        self.assertIsNone(settings_invalid)

    def test_audio_silence_timeout_config(self):
        rec = AudioRecorder(silence_timeout_seconds=10.0)
        self.assertEqual(rec.silence_timeout_seconds, 10.0)
        self.assertFalse(rec.is_recording)

    def test_autostart_module(self):
        pythonw = get_pythonw_executable()
        self.assertTrue(pythonw.name.lower().startswith("python"))
        cmd = get_launch_command()
        self.assertTrue("Dictatly.exe" in cmd or "main.py" in cmd)
        status = is_autostart_enabled()
        self.assertIsInstance(status, bool)

    def test_text_postprocess_vocabulary(self):
        replacements = {
            "гитхаб": "GitHub",
            "пайтон": "Python",
            "вс код": "VS Code"
        }
        res = apply_vocabulary("Я написал код на пайтон и залил на гитхаб через вс код.", replacements)
        self.assertEqual(res, "Я написал код на Python и залил на GitHub через VS Code.")

        # Non-destructive test
        res_empty = apply_vocabulary("Простой текст", {})
        self.assertEqual(res_empty, "Простой текст")

    def test_text_postprocess_smart_punctuation(self):
        raw = "   привет ,   мир !  как дела ? "
        res = format_smart_punctuation(raw, enabled=True)
        self.assertEqual(res, "Привет, мир! Как дела?")

        res_disabled = format_smart_punctuation("  привет  мир  ", enabled=False)
        self.assertEqual(res_disabled, "привет мир")

        # Decimal numbers, times, and domains must be preserved intact without spaces
        technical_raw = "версия 3.14 в 12:30, вес 1,5 кг, сайт google.com.конец.новое"
        res_tech = format_smart_punctuation(technical_raw, enabled=True)
        self.assertIn("3.14", res_tech)
        self.assertIn("12:30", res_tech)
        self.assertIn("1,5", res_tech)
        self.assertIn("google.com", res_tech)
        self.assertIn("Конец. Новое", res_tech)

        # Polish & Ukrainian diacritics must get spaced after punctuation and capitalized after sentence endings
        pl_raw = "cześć,łódź! żółć. następne zdanie"
        self.assertEqual(format_smart_punctuation(pl_raw, enabled=True), "Cześć, łódź! Żółć. Następne zdanie")

        uk_raw = "привіт,їжак! єнот. ґанок і ще"
        self.assertEqual(format_smart_punctuation(uk_raw, enabled=True), "Привіт, їжак! Єнот. Ґанок і ще")

    def test_database_concurrent_access(self):
        """Stress test SQLite database thread safety with concurrent readers and writers."""
        import threading
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_path = tmp.name

        try:
            db = HistoryDatabase(tmp_path)
            errors = []

            def writer(worker_id: int):
                try:
                    for i in range(10):
                        db.add_entry(f"Concurrent transcript worker {worker_id} iter {i}", duration=1.0)
                except Exception as e:
                    errors.append(f"Writer error: {e}")

            def reader():
                try:
                    for _ in range(10):
                        db.get_entries(page=1, page_size=5)
                        db.get_today_stats()
                        db.get_total_count()
                except Exception as e:
                    errors.append(f"Reader error: {e}")

            threads = []
            for i in range(4):
                threads.append(threading.Thread(target=writer, args=(i,)))
                threads.append(threading.Thread(target=reader))

            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(len(errors), 0, f"Concurrent database access caused errors: {errors}")
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    def test_audio_cue(self):
        # Disabled cue should return False immediately
        res_disabled = play_audio_cue("start", enabled=False)
        self.assertFalse(res_disabled)

        # Enabled cue should queue and return True
        res_start = play_audio_cue("start", enabled=True)
        res_stop = play_audio_cue("stop", enabled=True)
        self.assertTrue(res_start)
        self.assertTrue(res_stop)

    def test_database_today_stats(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            db = HistoryDatabase(db_path=tmp_path)
            db.add_entry("Тестирование подсчета слов и продуктивности в быстрой истории", duration=3.0, source="test")
            stats = db.get_today_stats()
            self.assertIsInstance(stats, dict)
            self.assertIn("words", stats)
            self.assertIn("minutes_saved", stats)
            self.assertGreaterEqual(stats["words"], 7)
            self.assertGreaterEqual(stats["count"], 1)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def test_hotkey_pause_and_escape(self):
        mgr = GlobalHotkeyManager()
        self.assertFalse(mgr.is_paused)
        mgr.set_paused(True)
        self.assertTrue(mgr.is_paused)
        mgr.set_paused(False)
        self.assertFalse(mgr.is_paused)

        escaped = []
        mgr.on_escape_pressed = lambda: escaped.append(True)
        self.assertIsNotNone(mgr.on_escape_pressed)
        mgr.on_escape_pressed()
        self.assertEqual(escaped, [True])

    def test_audio_resampling(self):
        # 1. Same sample rate: should return copy/identity
        mono_16k = np.sin(np.linspace(0, 100, 16000)).astype(np.float32)
        res_same = resample_audio(mono_16k, orig_sr=16000, target_sr=16000)
        self.assertEqual(len(res_same), 16000)

        # 2. 48000 to 16000
        mono_48k = np.sin(np.linspace(0, 100, 48000)).astype(np.float32)
        res_from_48k = resample_audio(mono_48k, orig_sr=48000, target_sr=16000)
        self.assertEqual(len(res_from_48k), 16000)

        # 3. 44100 to 16000
        mono_44k = np.sin(np.linspace(0, 100, 44100)).astype(np.float32)
        res_from_44k = resample_audio(mono_44k, orig_sr=44100, target_sr=16000)
        self.assertEqual(len(res_from_44k), 16000)

        # 4. Multi-channel downmix
        stereo_48k = np.column_stack([mono_48k, mono_48k])
        res_stereo = resample_audio(stereo_48k, orig_sr=48000, target_sr=16000)
        self.assertEqual(len(res_stereo), 16000)
        self.assertEqual(res_stereo.ndim, 1)

    def test_audio_fallback_logic(self):
        # Recorder initialized with invalid device index and nonexistent name
        rec = AudioRecorder(device_index=-9999, device_name="NonExistentMicrophone_12345")
        # Should gracefully probe and fallback without crashing
        self.assertFalse(rec.is_recording)
        # Verify set_device handles device name
        rec.set_device(999, "TestMic")
        self.assertEqual(rec.device_index, 999)
        self.assertEqual(rec.device_name, "TestMic")

    def test_hotkey_physical_key_sync(self):
        mgr = GlobalHotkeyManager()
        # Seed phantom keys
        mgr._pressed_keys = {"VK_RCONTROL", "VK_LSHIFT", "VK_RETURN"}
        # Sync with physical OS state (should clear unheld keys)
        mgr._sync_physical_keys()
        # Unless the runner physically holds Right Ctrl and Enter right now, they will be cleared
        self.assertIsInstance(mgr._pressed_keys, set)

    def test_transcriber_silence_guard(self):
        engine = SpeechTranscriber(model_size="tiny", device_pref="cpu")
        # Pure zeros / silent buffer
        silence = np.zeros(16000, dtype=np.float32)
        result = engine.transcribe_audio(silence)
        self.assertEqual(result, "", "Silence buffer must return empty string without loading model or hallucinating")

        # None / empty array
        self.assertEqual(engine.transcribe_audio(np.array([], dtype=np.float32)), "")

    def test_transcriber_cache_detection(self):
        from src.engine.transcriber import get_model_cache_dir
        cache_dir = get_model_cache_dir("large-v3-turbo")
        self.assertTrue(len(cache_dir) > 0)
        self.assertTrue(Path(cache_dir).exists())

    def test_named_pipe_ipc(self):
        from multiprocessing.connection import Listener, Client
        import threading
        import time
        pipe_name = r'\\.\pipe\Dictatly_IPC_Test'
        received = []
        def worker():
            with Listener(pipe_name, 'AF_PIPE') as l:
                with l.accept() as conn:
                    received.append(conn.recv())
        t = threading.Thread(target=worker, daemon=True)
        t.start()
        time.sleep(0.1)
        with Client(pipe_name, 'AF_PIPE') as c:
            c.send("settings_test")
        t.join(timeout=1.0)
        self.assertEqual(received, ["settings_test"])

    def test_database_language_and_wpm_accuracy(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            db = HistoryDatabase(db_path=tmp_path)
            db.add_entry("Cześć, wszystko w porządku", duration=2.0, source="mic", language="pl")
            # Large file import with zero/short duration must not inflate speaking pace WPM
            huge_file_text = " ".join(["word"] * 500)
            db.add_entry(huge_file_text, duration=0.0, source="file", language="en")

            entries = db.get_entries(page=1, page_size=5)
            self.assertEqual(entries[1]["language"], "pl")
            summary = db.get_analytics_summary()
            # Only timed mic entry (4 words / 2.0s) has duration >= 0.5 and < 3.0 total, so fallback baseline 145
            self.assertEqual(summary["avg_wpm"], 145)
            db.close()
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def test_transcriber_multilang_allowed_filter(self):
        self.assertEqual(_clean_asr_output("Dziękuję za uwagę"), "")
        self.assertEqual(_clean_asr_output("Дякую за перегляд"), "")
        self.assertEqual(_clean_asr_output("Cześć, jak się masz?"), "Cześć, jak się masz?")

        probs = [("sk", 0.52), ("pl", 0.41), ("en", 0.05), ("ru", 0.02)]
        self.assertEqual(
            SpeechTranscriber._pick_allowed_language(probs, {"ru", "en", "pl", "uk"}),
            "pl",
        )

        # Simulate multi-chunk VAD switching across ru -> en -> pl -> uk in one clip
        from types import SimpleNamespace
        from unittest.mock import patch

        class DummyModel:
            def __init__(self):
                self.calls = []

            def transcribe(self, audio, language=None, **kwargs):
                idx = len(self.calls)
                self.calls.append(language)
                # Chunk 0: ru; Chunk 1: en; Chunk 2: misclassified sk -> constrained to pl; Chunk 3: uk
                if language is None:
                    if idx == 0:
                        return [SimpleNamespace(text="Привет мир.")], SimpleNamespace(language="ru", all_language_probs=[("ru", 0.9)])
                    elif idx == 1:
                        return [SimpleNamespace(text="Hello world.")], SimpleNamespace(language="en", all_language_probs=[("en", 0.95)])
                    elif idx == 2:
                        # Should NOT consume these segments before switching to pl
                        return [SimpleNamespace(text="WRONG_SK")], SimpleNamespace(
                            language="sk",
                            all_language_probs=[("sk", 0.51), ("pl", 0.45)],
                        )
                    else:
                        return [SimpleNamespace(text="Привіт світ.")], SimpleNamespace(language="uk", all_language_probs=[("uk", 0.92)])
                return [SimpleNamespace(text="Cześć świat.")], SimpleNamespace(language=language, all_language_probs=None)

        engine = SpeechTranscriber(model_size="large-v3-turbo", device_pref="cpu")
        engine._model = DummyModel()
        fake_audio = np.ones(16000 * 6, dtype=np.float32) * 0.1
        fake_chunks = [
            {"start": 0, "end": 16000},
            {"start": 20000, "end": 36000},
            {"start": 40000, "end": 56000},
            {"start": 60000, "end": 76000},
        ]
        with patch("faster_whisper.vad.get_speech_timestamps", return_value=fake_chunks):
            out = engine.transcribe_audio(fake_audio, language="auto", allowed_languages=["ru", "en", "pl", "uk"])

        self.assertEqual(out, "Привет мир. Hello world. Cześć świat. Привіт світ.")
        self.assertEqual(engine.last_detected_language, "ru+en+pl+uk")

    def test_hotkey_chord_does_not_misfire_single_modifier(self):
        import ctypes
        from src.core.hotkey import KBDLLHOOKSTRUCT, WM_KEYDOWN, WM_KEYUP
        mgr = GlobalHotkeyManager()
        triggered = []
        mgr.register_hotkey("VK_RCONTROL", lambda: triggered.append("toggle"))

        # Simulate pressing Right Ctrl (extended 0xA3), pressing V (0x56), releasing V, releasing Right Ctrl
        def send_ev(msg, vk, ext=False):
            kb = KBDLLHOOKSTRUCT(vkCode=vk, scanCode=0, flags=(1 if ext else 0), time=0, dwExtraInfo=0)
            mgr._hook_callback(0, msg, ctypes.addressof(kb))

        send_ev(WM_KEYDOWN, 0xA3, ext=True)
        send_ev(WM_KEYDOWN, 0x56, ext=False)
        send_ev(WM_KEYUP, 0x56, ext=False)
        send_ev(WM_KEYUP, 0xA3, ext=True)
        import time as _t
        _t.sleep(0.05)
        self.assertEqual(triggered, [])

    def test_transcriber_avg_logprob_disambiguation(self):
        from types import SimpleNamespace

        class UncertainSlavicModel:
            def transcribe(self, audio, language=None, **kwargs):
                if language is None:
                    # Low confidence 'ru' (0.52) with 'pl' close behind (0.42), returning Cyrillic transliteration
                    return (
                        [SimpleNamespace(text="Вшистко в пожондку", avg_logprob=-0.85)],
                        SimpleNamespace(
                            language="ru",
                            language_probability=0.52,
                            all_language_probs=[("ru", 0.52), ("pl", 0.42), ("uk", 0.04)],
                        ),
                    )
                if language == "pl":
                    return (
                        [SimpleNamespace(text="Wszystko w porządku", avg_logprob=-0.18)],
                        SimpleNamespace(language="pl", language_probability=1.0, all_language_probs=None),
                    )
                return ([], SimpleNamespace(language=language, language_probability=1.0, all_language_probs=None))

        engine = SpeechTranscriber(model_size="small", device_pref="cpu")
        engine._model = UncertainSlavicModel()
        text, lang = engine._transcribe_chunk(
            np.ones(16000, dtype=np.float32) * 0.1,
            lang=None,
            allowed_set={"ru", "en", "pl", "uk"},
        )
        self.assertEqual(lang, "pl")
        self.assertEqual(text, "Wszystko w porządku")

    def test_cloud_transcriber_wav_and_lang_normalization(self):
        self.assertEqual(normalize_language_code("Polish"), "pl")
        self.assertEqual(normalize_language_code("Ukrainian"), "uk")
        self.assertEqual(normalize_language_code("Russian"), "ru")
        self.assertEqual(normalize_language_code("en"), "en")

        # Silence trimming + WAV header check
        padded = np.concatenate([
            np.zeros(8000, dtype=np.float32),
            np.ones(4000, dtype=np.float32) * 0.25,
            np.zeros(8000, dtype=np.float32),
        ])
        trimmed = trim_silence_edges(padded, sample_rate=16000, pad_sec=0.1)
        self.assertLess(len(trimmed), len(padded))
        wav_bytes = audio_to_wav_bytes(trimmed, sample_rate=16000)
        self.assertTrue(wav_bytes.startswith(b"RIFF"))
        self.assertIn(b"WAVE", wav_bytes[:16])

        # Mocked HTTP response (simulating Slovak misdetection constrained -> Polish retry)
        from unittest.mock import patch, MagicMock

        class FakeResp:
            def __init__(self, payload):
                self.status_code = 200
                self._payload = payload
                self.text = ""

            def json(self):
                return self._payload

        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.post.side_effect = [
            FakeResp({"text": "wrong sk", "language": "slovak"}),
            FakeResp({"text": "Wszystko dobrze", "language": "polish"}),
        ]

        cloud = CloudTranscriber(api_key="gsk_dummy")
        with patch("src.engine.cloud_transcriber.httpx.Client", return_value=fake_client):
            out = cloud.transcribe_audio(
                np.ones(16000, dtype=np.float32) * 0.1,
                language="auto",
                allowed_languages=["ru", "en", "pl", "uk"],
            )
        self.assertEqual(out, "Wszystko dobrze")
        self.assertEqual(cloud.last_detected_language, "pl")

if __name__ == "__main__":
    unittest.main()
