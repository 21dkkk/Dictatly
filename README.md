<p align="center">
  <img src="resources/app_icon.png" width="128" height="128" alt="Dictatly Icon" />
</p>

<h1 align="center">Dictatly</h1>

<p align="center">
  <b>Fast, lightweight speech-to-text dictation and transcription utility for Windows 10 & 11.</b>
</p>

<p align="center">
  <a href="https://github.com/21dkkk/Dictatly/actions/workflows/test.yml">
    <img src="https://github.com/21dkkk/Dictatly/actions/workflows/test.yml/badge.svg" alt="CI Status" />
  </a>
  <a href="https://microsoft.com/windows">
    <img src="https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011%20(64--bit)-0078D4?logo=windows&logoColor=white" alt="Platform" />
  </a>
  <a href="https://python.org">
    <img src="https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12-3776AB?logo=python&logoColor=white" alt="Python" />
  </a>
  <a href="https://github.com/SYSTRAN/faster-whisper">
    <img src="https://img.shields.io/badge/ASR-Groq%20Cloud%20%7C%20Faster--Whisper-76B900?logo=nvidia&logoColor=white" alt="Engine" />
  </a>
  <a href="https://qt.io">
    <img src="https://img.shields.io/badge/GUI-PySide6%20(Qt6)-41CD52?logo=qt&logoColor=white" alt="UI" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT" />
  </a>
</p>

---

## Overview

**Dictatly** is a desktop speech-to-text dictation and batch audio transcription client for Windows 10/11. It supports two ASR execution backends and two primary workflows:

- **ASR Backends:**
  - **Hybrid / Cloud (Groq Free Tier):** Sends trimmed 16 kHz PCM WAV clips to `whisper-large-v3` or `whisper-large-v3-turbo` over HTTPS (`0 MB` of model weights on disk, no GPU required, free tier up to 2,000 requests/day and 8 audio hours/day, automatic local fallback in `auto` mode).
  - **Local Offline (`faster-whisper`):** Runs entirely offline on NVIDIA CUDA (`float16`) or multi-core CPU (`int8`) with `small`, `base`, or `large-v3-turbo`.
- **Workflows:**
  1. **Caret-Anchored HUD:** A floating, non-activating capsule widget (`WS_EX_NOACTIVATE`) positioned near the active text cursor that injects recognized text into whichever application has focus (IDE, browser, messenger, terminal).
  2. **History & Analytics Hub:** A 3-tab window with searchable transcript history, speaking-pace analytics, and drag-and-drop batch audio file transcription to `.txt`.

In `local` mode, no audio or text ever leaves the device. API keys for Cloud ASR and optional AI text cleanup are stored locally encrypted with Windows DPAPI (`CryptProtectData`).

```
                  ┌───────────────────────────────┐
                  │       ılı   [ ● ● ● ● ]       │  ← Floating Caret HUD
                  └───────────────┬───────────────┘
                                  ▼
           [ Active Caret in VS Code / Telegram / Browser ]
```

---

## System Architecture & Data Flow

```
┌──────────────────────────────────────────────────────────────────────────┐
│                             INPUT SOURCES                                │
│   Microphone (WASAPI RMS Stream)    │   Audio Files (.mp3, .wav, .m4a...)│
└───────────────────────┬───────────────────────────────┬──────────────────┘
                        │                               │
                        ▼                               ▼
┌──────────────────────────────────────────────────────────────────────────┐
│                      HYBRID ASR & LANGUAGE ROUTING                       │
│   • Cloud: Groq whisper-large-v3 / turbo (0 MB disk, VAD-trimmed WAV)    │
│   • Local: faster-whisper (CUDA FP16 / CPU int8) + Silero VAD splitting  │
│   • Constrained Auto-Detect Pool (RU / EN / PL / UK) & logprob scoring   │
└───────────────────────────────────────┬──────────────────────────────────┘
                                        ▼
┌──────────────────────────────────────────────────────────────────────────┐
│                         TEXT POST-PROCESSING PIPELINE                    │
│   • Unicode Smart Punctuation & Capitalization (RU, EN, PL, UK scripts)  │
│   • Custom Vocabulary Dictionary (e.g., 'пайтон' -> 'Python')            │
│   • Optional DPAPI-Secured Cloud AI Post-Processor                       │
└───────────────────────┬───────────────────────────────┬──────────────────┘
                        │                               │
                        ▼                               ▼
┌─────────────────────────────────┐   ┌────────────────────────────────────┐
│      ACTIVE CARET INJECTION     │   │      PERSISTENCE & ANALYTICS       │
│  Win32 AttachThreadInput +      │   │  SQLite Database (WAL Mode)        │
│  Hardware Scan Code Simulation  │   │  • Language Tags & Searchable Log  │
│  (Never steals window focus)    │   │  • Activity & Velocity Charts      │
└─────────────────────────────────┘   └────────────────────────────────────┘
```

---

## Features

- **Hybrid Cloud & Local ASR:** Choose between `Hybrid (Cloud -> Local fallback)`, `Cloud Only (Groq Free, 0 MB weights)`, or `Local Offline (faster-whisper)`. When Cloud ASR is active, local weights are not pre-loaded into RAM or VRAM at startup.
- **Multi-Language Dictation (RU / EN / PL / UK):**
  - Switch manually in two clicks from the system tray submenu or cycle on the fly via hotkey (`Right Shift + Right Alt`).
  - In `auto` mode, Silero VAD splits speech at natural pauses (`>= 550 ms`) so sequential phrases in different languages can be recognized inside a single recording.
  - Constrain auto-detection to active languages (`auto_languages`) and use top-2 `avg_logprob` disambiguation on low-confidence short clips to reduce Russian/Polish/Ukrainian misclassifications.
- **Unicode-Aware Post-Processing:** Automatic spacing and post-sentence capitalization across Cyrillic and Latin diacritics (`ą, ć, ę, ł, ń, ó, ś, ź, ż, є, і, ї, ґ`), while preserving decimal numbers (`3.14`, `1,5`), clock times (`12:30`), and ASCII domains (`google.com`). Includes a custom term replacement dictionary.
- **Low-Overhead Background Operation:** Animation and preview timers stop automatically when windows hide or the HUD returns to `IDLE`. Recording enforces a 20-minute buffer cap (`MAX_RECORDING_SECONDS`) and pre-ASR RMS silence gate (`rms >= 0.002`).
- **Resilient Audio Pipeline:** Multi-tier hardware fallback (`device_index` -> `device_name` -> default device -> enumeration) with native sample rate probing (16 kHz, 44.1 kHz, 48 kHz) and linear interpolation resampling.
- **Low-Level Keyboard Hook:** Dedicated `WH_KEYBOARD_LL` message pump with physical key state synchronization (`GetAsyncKeyState`), chord protection (prevents misfires after `Right Ctrl + V` or Polish `AltGr + L`), and background watchdog recovery.
- **Reliable Text Injection:** Restores target window focus via `AttachThreadInput`, waits on Windows clipboard locks (`GetOpenClipboardWindow`), releases only physically held modifiers, and sends `Ctrl+V` using hardware scan codes.
- **Batch File Transcription & Analytics:** Drag-and-drop `.mp3`, `.wav`, `.m4a`, `.aac`, `.flac`, `.ogg`, and `.wma` files for background transcription to `.txt`, with per-entry language tags, copy/clear controls, export folder shortcut, and WPM/volume charts (file imports excluded from speaking pace metrics).
- **DPAPI Credential Storage & Bilingual UI:** API keys are encrypted per-user with Windows `CryptProtectData`. Interface available in Russian and English.

---

## Default Keyboard Shortcuts

| Shortcut | Action | Description |
| :--- | :--- | :--- |
| <kbd>Right Ctrl</kbd> | **Toggle Dictation** | Press once to start recording; press again to transcribe and insert text at active cursor (supports Push-to-Talk in Settings). |
| <kbd>Right Shift</kbd> + <kbd>Right Ctrl</kbd> | **Alternative Finish** | Finishes recording and inverts the configured "Enter after insert" setting. |
| <kbd>Right Alt</kbd> + <kbd>Right Ctrl</kbd> | **History & Analytics Hub** | Opens transcript history, productivity analytics, and batch audio import. |
| <kbd>Right Shift</kbd> + <kbd>Right Alt</kbd> | **Cycle Dictation Language** | Cycles active dictation language (`Auto -> RU -> EN -> PL -> UK`). |
| <kbd>Esc</kbd> | **Cancel Dictation** | Discards the current recording without inserting text. |

> [!TIP]
> All hotkeys and trigger mode (`Toggle` vs `Push-to-Talk`) can be rebound in **Settings**.

---

## System Requirements

- **Operating System:** Windows 10 (Build 19041+) or Windows 11 (64-bit).
- **Python:** 3.10, 3.11, or 3.12 (64-bit).
- **Audio:** Any standard microphone or audio input device (WASAPI supported).
- **Compute / ASR:**
  - **Cloud Mode (0 MB weights):** Any CPU/laptop with internet access and a free API key from [console.groq.com](https://console.groq.com) (no credit card required).
  - **Local CPU Mode:** Multi-core x64 CPU (`small` ~245 MB or `base` ~145 MB `int8`).
  - **Local GPU Mode (Optional):** NVIDIA GPU with CUDA 12 (`nvidia-cublas-cu12`, installed automatically by `install.ps1` only when an NVIDIA GPU is present).

---

## Installation & Quick Start

### Method 1: One-Line PowerShell Installer (Recommended)

1. Press <kbd>Win</kbd> + <kbd>R</kbd>, type `powershell`, and press <kbd>Enter</kbd>.
2. Run:

```powershell
irm https://raw.githubusercontent.com/21dkkk/Dictatly/main/install.ps1 | iex
```

What `install.ps1` does:
- Checks for Python 3.10+ (installs Python 3.12 via `winget` or the official installer if missing);
- Extracts application files to `%LOCALAPPDATA%\Dictatly`;
- Creates an isolated `venv` and installs core dependencies (`requirements.txt`), installing `nvidia-cublas-cu12` only if an NVIDIA GPU is detected;
- Pre-caches the lightweight local `small` Whisper model (~245 MB) by default (pass `-SkipModel` for Cloud-only 0 MB setup, or `-Model large-v3-turbo` for maximum offline accuracy);
- Compiles the native Windows launcher (`Dictatly.exe`) via `csc.exe` and creates Desktop / Start Menu shortcuts.

---

### Method 2: Developer Setup (Git + Python)

#### 1. Clone the Repository

```powershell
git clone https://github.com/21dkkk/Dictatly.git
cd Dictatly
```

#### 2. Set Up Virtual Environment

```powershell
python -m venv venv
.\venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

*(Optional, only for local NVIDIA GPU acceleration)*:

```powershell
pip install nvidia-cublas-cu12
```

#### 3. Launching Dictatly

- **Native Launcher (Zero Console Window):** Launch `Dictatly.exe` (compile via `python scripts/build_launcher.py`).
- **Silent Background Launch:** Double-click `Dictatly.vbs`.
- **Terminal Launch:**
  ```powershell
  .\run.bat
  # or: python main.py
  ```
- **Direct Settings / History Window:**
  ```powershell
  .\settings.bat   # or: python main.py --settings
  .\history.bat    # or: python main.py --history
  ```

### Optional: Free Cloud ASR Setup (0 MB Model Storage)

1. Open **Settings** from the system tray (or run `python main.py --settings`).
2. Under **Speech Recognition (Cloud / Local)**, select **Hybrid** or **Cloud Only**.
3. Create a free API key at [console.groq.com](https://console.groq.com) (no credit card required), paste it into **API Key**, and click **Test Connection**.
   - If you already configured a Groq key in **AI Text Cleanup**, leaving the ASR key blank automatically reuses it.

---

## Repository Structure

```
Dictatly/
├── main.py                        # Entry point, CUDA DLL path setup & single-instance mutex
├── install.ps1                    # Automated PowerShell installer
├── requirements.txt               # Core Python dependencies
├── Dictatly.vbs                   # Silent WScript launcher
├── run.bat / settings.bat / history.bat
├── resources/                     # App icons (.ico/.png) and vector SVG icons
├── scripts/
│   ├── build_launcher.py          # C# launcher compiler (Dictatly.exe)
│   ├── generate_app_icon.py       # Icon generator utility
│   ├── install.ps1                # Wrapper calling root install.ps1
│   └── stop_existing.py           # Process cleanup helper
├── src/
│   ├── app.py                     # Main coordinator, hybrid ASR routing, IPC server
│   ├── config.py                  # JSON settings manager (%APPDATA%/Dictatly)
│   ├── localization.py            # RU / EN UI dictionary
│   ├── core/
│   │   ├── audio.py               # WASAPI capture, resampling, RMS & duration caps
│   │   ├── autostart.py           # Windows Startup shortcut manager
│   │   ├── caret.py               # Active caret position tracker (GetGUIThreadInfo)
│   │   ├── database.py            # Thread-safe SQLite history & analytics (WAL mode)
│   │   ├── hotkey.py              # Win32 WH_KEYBOARD_LL hook & watchdog
│   │   ├── injector.py            # Focus-restoring UTF-16LE clipboard text injector
│   │   ├── security.py            # Windows DPAPI encryption (CryptProtectData)
│   │   ├── sound.py               # Synthesized acoustic key click cues
│   │   └── text_postprocess.py    # Unicode punctuation & vocabulary replacements
│   ├── engine/
│   │   ├── transcriber.py         # Local Faster-Whisper ASR + Silero VAD + logprob scoring
│   │   ├── cloud_transcriber.py   # Groq / OpenAI-compatible Cloud STT client
│   │   └── ai_cleaner.py          # Optional OpenAI-compatible text post-processor
│   └── ui/
│       ├── hud.py                 # Floating capsule HUD & preview canvas
│       ├── icons.py               # High-DPI SVG icon renderer & cache
│       ├── settings_window.py     # Settings window (ASR, hotkeys, audio, AI)
│       ├── history_window.py      # History, analytics charts & batch file import
│       ├── onboarding_dialog.py   # First-run setup dialog
│       └── tray.py                # System tray icon, language submenu & controls
└── tests/
    ├── test_all.py                # Core, ASR routing, security, and concurrency tests
    └── test_ui.py                 # Headless PySide6 UI tests (QT_QPA_PLATFORM=offscreen)
```

---

## Testing

Run the full test suite (core, ASR logic, and headless PySide6 UI):

```powershell
.\venv\Scripts\python.exe -m unittest discover tests -v
```

---

## Security & Privacy

1. **Configurable Data Boundary:** In `local` mode, all audio stays in local memory/VRAM and is discarded right after transcription. In `cloud` / `hybrid` mode, audio is sent only to the endpoint configured by the user (`api.groq.com` by default).
2. **DPAPI Key Storage:** Cloud ASR and AI cleanup keys are encrypted via Windows DPAPI (`CryptProtectData`), bound to the current Windows user account.
3. **Single Instance Guarantee:** Enforced via a session-local Win32 mutex (`Dictatly_SingleInstance_Mutex_Session`) and Named Pipe IPC (`\\.\pipe\Dictatly_IPC`).
4. **Native Process Management:** Process checks and restarts use PowerShell CIM cmdlets rather than deprecated `wmic.exe`.

---

## Author

Created and maintained by **[21dkkk](https://github.com/21dkkk)**.

---

## License

This project is licensed under the [MIT License](LICENSE).
