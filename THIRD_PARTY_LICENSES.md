# Third-Party Licenses and Model Provenance

> **Note**: This document tracks verified dependency versions, license identifiers, copyright notices, and model provenance for VoxControl. It does **not** constitute legal certification. Commercial readiness is not claimed until the full dependency, model-weight, and packaging audit is completed.

---

## 1. Python Runtime & Installed Dependencies (`.venv`)

| Package | Version | License Identifier | Official License URL | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| Python (stdlib, `tkinter`, `winreg`, `subprocess`) | 3.13.2 | PSF-2.0 | https://docs.python.org/3/license.html | Core runtime and desktop GUI (`tkinter` 8.6) |
| `httpx` | 0.28.1 | BSD-3-Clause | https://github.com/encode/httpx/blob/master/LICENSE.md | Local HTTP communication with Ollama API |
| `pydantic` | 2.14.1 | MIT | https://github.com/pydantic/pydantic/blob/main/LICENSE | Strict JSON schema validation for AI outputs |
| `PyAutoGUI` | 0.9.54 | BSD-3-Clause | https://github.com/asweigart/pyautogui/blob/master/LICENSE.txt | Keyboard shortcuts, typing, and scrolling |
| `pywin32` | 312 | PSF-2.0 | https://github.com/mhammond/pywin32/blob/main/Pythonwin/License.txt | Windows window enumeration and foreground focus checks |
| `playwright` | 1.65.3 | Apache-2.0 | https://github.com/microsoft/playwright-python/blob/main/LICENSE | CDP control (Chromium) and managed Firefox DOM actions |
| `sounddevice` | 0.5.6 | MIT | https://github.com/spatialaudio/python-sounddevice/blob/master/LICENSE | Push-to-talk in-memory microphone audio capture |
| `numpy` | 2.1.1 | BSD-3-Clause (bundles OpenBLAS BSD-3-Clause; MinGW/GCC runtime with GCC Runtime Library Exception) | https://github.com/numpy/numpy/blob/main/LICENSE.txt | In-memory audio array handling |
| `pytest` | 9.2.0 | MIT | https://github.com/pytest-dev/pytest/blob/main/LICENSE | Automated test suite |

### Transitive Dependencies (Installed in `.venv`)
- `anyio` (4.16.0, MIT), `httpcore` (1.0.9, BSD-3-Clause), `h11` (0.16.0, MIT), `certifi` (2026.11.20, MPL-2.0), `idna` (3.21, BSD-3-Clause)
- `pydantic-core` (2.50.1, MIT), `annotated-types` (0.8.0, MIT), `typing-extensions` (4.16.0, PSF-2.0), `typing-inspection` (0.4.5, MIT)
- `PyGetWindow` (0.0.9, BSD-3-Clause), `PyMsgBox` (2.0.1, BSD-3-Clause), `PyRect` (0.2.0, BSD-3-Clause), `PyScreeze` (1.0.1, BSD-3-Clause), `pytweening` (1.2.0, BSD-3-Clause), `pyperclip` (1.11.0, BSD-3-Clause), `MouseInfo` (0.1.3, GPL-3.0-or-later / BSD — *verify before commercial packaging; MouseInfo is an optional PyAutoGUI transitive dep not directly invoked by VoxControl*)
- `greenlet` (3.5.6, MIT), `cffi` (2.1.1, MIT), `pycparser` (3.12, BSD-3-Clause)
- `colorama` (0.4.6, BSD-3-Clause), `iniconfig` (2.3.1, MIT), `packaging` (26.4, Apache-2.0 OR BSD-2-Clause), `pluggy` (1.7.0, MIT), `Pygments` (2.21.0, BSD-2-Clause)

---

## 2. Local LLM Runtime & Model Provenance (External to `.venv`)

| Component | Version / ID | License | Official License URL | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Ollama** (runtime) | `0.30.10` | MIT | https://github.com/ollama/ollama/blob/main/LICENSE | Runtime license only; does **not** cover models run through Ollama. |
| **`llama3.2:3b`** (dev model) | ID `a80c4f17acd5` (2.0 GB) | Meta Llama 3.2 Community License Agreement | https://www.llama.com/llama3_2/license/ | Non-OSI commercial license (<700M MAU). Requires license inclusion, attribution notice, `"Built with Llama"` notice, and AUP compliance if distributed. Not bundled by VoxControl. |

---

## 3. Pending Audits (Not Yet Installed or Downloaded)

- **Speech-to-Text Library (`faster-whisper` + `ctranslate2`)**: Planned for Stage 6 (both MIT).
- **Speech Model Weights** (e.g., `Systran/faster-whisper-tiny.en` / `base.en`): Will be audited individually (exact `LICENSE` file, Hugging Face repo ID, and commit hash) before any download in Stage 6.
- **Alternative Commercial LLM Candidates**: Any future alternative model (e.g., specific Qwen or Phi variants) will be audited per exact model artifact before commercial distribution.
