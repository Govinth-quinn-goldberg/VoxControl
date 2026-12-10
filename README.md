# VoxControl

**VoxControl** is a local-first Windows desktop voice-controlled browser assistant powered by local speech-to-text, a local LLM via Ollama, strict JSON schema validation, and browser automation.

> **Current Status**: Stage 1 complete (project structure, `.venv`, `requirements.txt`, `THIRD_PARTY_LICENSES.md`, and `README.md`). Browser automation, AI interpretation, and voice capture are stubbed for upcoming stages.

---

## Target Environment

- **OS**: Windows 11 (64-bit)
- **Python**: 3.13.x
- **Hardware**: Intel i5, 16 GB RAM, CPU-only (no dedicated GPU required)
- **Local LLM Runtime**: Ollama (`0.30.10` verified locally) with `llama3.2:3b`

---

## Setup Instructions

1. **Create and activate the virtual environment** (if not already created):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. **Install pinned Python dependencies**:
   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

3. **Verify Ollama and local model**:
   ```powershell
   ollama --version
   ollama list
   ```
   Ensure `llama3.2:3b` is available locally (or pull it via `ollama pull llama3.2:3b`). VoxControl does not bundle Ollama or LLM weights.

4. **Run tests** (once implemented in Stage 2+):
   ```powershell
   .\.venv\Scripts\pytest.exe
   ```

---

## Architecture Overview

- `voice/` — Push-to-talk microphone capture (`sounddevice`) and local STT (`faster-whisper`, Stage 6).
- `ai/` — Local Ollama HTTP client, prompt/ambiguity rules, and strict Pydantic schema validation.
- `core/` — 13-action allowlist (`action_registry.py`), mapping, and safe execution with confirmation & Stop cancellation.
- `browsers/` — Windows browser detection, launching, focus verification, OS-shortcut actions, and Playwright DOM actions.
- `interface/` — Standalone Tkinter desktop GUI.
- `tests/` — Unit and integration tests.

---

## Supported Browsers & Limitations

VoxControl separates **Existing User Session (OS-Shortcut Mode)** from **Dedicated Automation Session (Playwright Mode)** and never falls back silently:

- **Google Chrome / Microsoft Edge / Brave**:
  - *Existing User Session*: OS-level keyboard shortcuts after verifying foreground window focus. No DOM inspection (`open_search_result` unsupported).
  - *Dedicated Automation Session*: Launched with a dedicated `--user-data-dir` and `--remote-debugging-port` for Playwright CDP (`connect_over_cdp`). Supports DOM actions without accessing personal cookies or passwords.
- **Mozilla Firefox**:
  - *Existing User Session*: OS-level keyboard shortcuts after verifying foreground window focus.
  - *Dedicated Automation Session*: Playwright-managed Firefox session with an isolated profile (not the user's normal Firefox session).

## Version 1 Scope & Security

- Browser control only (no general desktop automation).
- Purchases, form submissions, and sending messages are **out of scope** for Version 1.
- No arbitrary code or shell command execution from voice or LLM output.
- Strict allowlist and argument sanitization; `type_text` refuses or asks confirmation when target fields cannot be verified as safe.
- No browser passwords, cookies, or browsing history are read or sent to Ollama.
