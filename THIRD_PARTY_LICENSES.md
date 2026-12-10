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
| `comtypes` | 1.5.0 | MIT | https://github.com/enthought/comtypes/blob/main/LICENSE.txt | In-process Windows UI Automation (`IUIAutomation`) for webpage element inspection |
| `playwright` | 1.65.3 | Apache-2.0 | https://github.com/microsoft/playwright-python/blob/main/LICENSE | CDP control (Chromium) and managed Firefox DOM actions |
| `sounddevice` | 0.5.6 | MIT | https://github.com/spatialaudio/python-sounddevice/blob/master/LICENSE | Push-to-talk in-memory microphone audio capture |
| `numpy` | 2.1.1 | BSD-3-Clause (bundles OpenBLAS BSD-3-Clause; MinGW/GCC runtime with GCC Runtime Library Exception) | https://github.com/numpy/numpy/blob/main/LICENSE.txt | In-memory audio array handling |
| `faster-whisper` | 1.2.1 | MIT | https://github.com/SYSTRAN/faster-whisper/blob/master/LICENSE | Local CPU speech-to-text (dev `.venv` only until `av` restriction is resolved) |
| `ctranslate2` | 4.9.2 | MIT | https://github.com/OpenNMT/CTranslate2/blob/master/LICENSE | C++ Transformer inference backend for `faster-whisper` |
| `pytest` | 9.2.0 | MIT | https://github.com/pytest-dev/pytest/blob/main/LICENSE | Automated test suite |

### Transitive Dependencies (Installed in `.venv`)
- `anyio` (4.16.0, MIT), `httpcore` (1.0.9, BSD-3-Clause), `h11` (0.16.0, MIT), `certifi` (2026.11.20, MPL-2.0), `idna` (3.21, BSD-3-Clause)
- `pydantic-core` (2.50.1, MIT), `annotated-types` (0.8.0, MIT), `typing-extensions` (4.16.0, PSF-2.0), `typing-inspection` (0.4.5, MIT)
- `PyGetWindow` (0.0.9, BSD-3-Clause), `PyMsgBox` (2.0.1, BSD-3-Clause), `PyRect` (0.2.0, BSD-3-Clause), `PyScreeze` (1.0.1, BSD-3-Clause), `pytweening` (1.2.0, BSD-3-Clause), `pyperclip` (1.11.0, BSD-3-Clause), `MouseInfo` (0.1.3, GPL-3.0-or-later / BSD — **commercial packaging blocker**: unused optional PyAutoGUI transitive dep)
- `greenlet` (3.5.6, MIT), `cffi` (2.1.1, MIT), `pycparser` (3.12, BSD-3-Clause)
- `colorama` (0.4.6, BSD-3-Clause), `iniconfig` (2.3.1, MIT), `packaging` (26.4, Apache-2.0 OR BSD-2-Clause), `pluggy` (1.7.0, MIT), `Pygments` (2.21.0, BSD-2-Clause)
- `faster-whisper` transitive deps: `huggingface-hub` (2.6.0, Apache-2.0), `tokenizers` (0.23.3, Apache-2.0), `onnxruntime` (1.32.0, MIT), `tqdm` (4.70.1, MPL-2.0 / MIT), `PyYAML` (6.0.4, MIT), `click` (8.5.1, BSD-3-Clause), `filelock` (4.4.2, Unlicense), `fsspec` (2026.9.0, BSD-3-Clause), `hf-xet` (1.8.2, Apache-2.0), `httpx2` (2.18.1, BSD-3-Clause), `httpcore2` (2.18.1, BSD-3-Clause), `truststore` (0.10.5, MIT), `flatbuffers` (25.12.19, Apache-2.0), `protobuf` (7.37.0, BSD-3-Clause)
- **`av` (PyAV `19.0.2`) — COMMERCIAL DISTRIBUTION RESTRICTION**:
  - PyAV Python wrapper source is BSD-3-Clause, **but the installed PyPI wheel (`av-19.0.2-cp312-abi3-win_amd64.whl`) bundles GPL-compiled FFmpeg libraries**.
  - **Restriction**: Do **not** bundle or redistribute the standard `av` PyPI wheel or its bundled FFmpeg DLLs in a commercial release. Must be replaced (e.g., LGPL-only FFmpeg `--no-binary av` build or direct `ctranslate2` inference without `av`) before commercial packaging.

---

## 2. Local LLM & Speech Model Provenance (External to `.venv`)

| Component | Version / Revision | License | Official License URL | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Ollama** (runtime) | `0.30.10` | MIT | https://github.com/ollama/ollama/blob/main/LICENSE | Runtime license only; does **not** cover models run through Ollama. |
| **`llama3.2:3b`** (dev LLM) | ID `a80c4f17acd5` (2.0 GB) | Meta Llama 3.2 Community License Agreement | https://www.llama.com/llama3_2/license/ | Non-OSI commercial license (<700M MAU). Requires license inclusion, attribution notice, `"Built with Llama"` notice, and AUP compliance if distributed. Not bundled by VoxControl. |
| **`Systran/faster-whisper-tiny.en`** (dev STT) | Commit `0d3d19a32d3338f10357c0889762bd8d64bbdeba` | MIT | https://huggingface.co/Systran/faster-whisper-tiny.en | CTranslate2 conversion of `openai/whisper-tiny.en`. Requires MIT copyright & license notice. Downloaded to local Hugging Face cache for dev only; not bundled or redistributed. |

---

## 3. Pending Audits & Commercial Blockers

- **Commercial Blockers Before Stage 9 Packaging**:
  1. `av==19.0.2` PyPI wheel (GPL FFmpeg binaries).
  2. `MouseInfo==0.1.3` transitive dependency of `PyAutoGUI`.
  3. `llama3.2:3b` Meta Llama 3.2 Community License obligations (or evaluating a permissive alternative LLM per exact model artifact).
- **Not Downloaded**: `Systran/faster-whisper-base.en` has not been downloaded yet (only `tiny.en` is evaluated in Stage 6).
