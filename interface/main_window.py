"""Main Tkinter desktop window for VoxControl."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import queue
import threading
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from ai.ollama_client import OllamaError
from ai.response_validator import ActionPlan, ClarificationRequest, UnsupportedRequest
from browsers.browser_detector import BrowserInfo, BrowserName
from browsers.browser_launcher import SessionMode
from core.command_pipeline import TextCommandPipeline
from voice.microphone import MicrophoneError
from voice.speech_processor import SpeechProcessingResult, SpeechProcessor

# Modern dark palette
BG_MAIN = "#0f172a"
BG_CARD = "#1e293b"
BG_INPUT = "#0b1220"
FG_PRIMARY = "#f8fafc"
FG_MUTED = "#94a3b8"
ACCENT_BLUE = "#38bdf8"
ACCENT_BLUE_ACTIVE = "#0284c7"
ACCENT_RED = "#ef4444"
ACCENT_RED_ACTIVE = "#dc2626"
ACCENT_GREEN = "#22c55e"
ACCENT_AMBER = "#f59e0b"
BORDER_COLOR = "#334155"


@dataclass(frozen=True)
class _GuiEvent:
    """Thread-safe message passed from worker threads to the Tkinter UI loop."""

    kind: str  # "health" | "stage" | "speech_result" | "error"
    payload: Any


class VoxControlWindow:
    """Clean, dark-themed Windows desktop interface for VoxControl."""

    def __init__(
        self,
        root: tk.Tk,
        speech_processor: SpeechProcessor,
        text_pipeline: TextCommandPipeline,
        browser_info: dict[BrowserName, BrowserInfo],
        health_check_fn: Callable[[], tuple[bool, str]] | None = None,
    ) -> None:
        self.root = root
        self.speech_processor = speech_processor
        self.text_pipeline = text_pipeline
        self.browser_info = browser_info
        self._health_check_fn = health_check_fn

        self._ui_queue: queue.Queue[_GuiEvent] = queue.Queue()
        self._worker_busy = False
        self._is_listening = False
        self._after_id: str | None = None

        self._installed_browsers: list[BrowserName] = [
            name for name, info in browser_info.items() if info.installed
        ]

        self.selected_browser_var = tk.StringVar()
        self.session_mode_var = tk.StringVar(value="normal")
        self.mic_status_var = tk.StringVar(value="Ready — Hold 'Push to Talk' to speak")
        self.ollama_status_var = tk.StringVar(value="Checking local Ollama...")
        self.transcript_var = tk.StringVar(value="—")
        self.action_var = tk.StringVar(value="—")
        self.execution_status_var = tk.StringVar(value="Idle")

        self._configure_window()
        self._build_ui()
        self._init_browser_selection()
        self._schedule_queue_poll()
        self._run_startup_health_check()

    def _configure_window(self) -> None:
        self.root.title("VoxControl — Voice Browser Assistant")
        self.root.geometry("760x680")
        self.root.minsize(680, 600)
        self.root.configure(bg=BG_MAIN)

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TCombobox", fieldbackground=BG_INPUT, background=BG_CARD, foreground=FG_PRIMARY)
        style.configure("Dark.TFrame", background=BG_MAIN)
        style.configure("Card.TFrame", background=BG_CARD)

    def _build_ui(self) -> None:
        container = tk.Frame(self.root, bg=BG_MAIN, padx=20, pady=16)
        container.pack(fill=tk.BOTH, expand=True)

        # Header
        header = tk.Frame(container, bg=BG_MAIN)
        header.pack(fill=tk.X, pady=(0, 12))
        tk.Label(
            header,
            text="VoxControl",
            font=("Segoe UI", 20, "bold"),
            fg=FG_PRIMARY,
            bg=BG_MAIN,
        ).pack(side=tk.LEFT)

        self.ollama_status_label = tk.Label(
            header,
            textvariable=self.ollama_status_var,
            font=("Segoe UI", 9),
            fg=FG_MUTED,
            bg=BG_MAIN,
        )
        self.ollama_status_label.pack(side=tk.RIGHT, pady=(6, 0))

        # Browser & Session Controls Card
        controls_card = tk.Frame(
            container, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=14, pady=12
        )
        controls_card.pack(fill=tk.X, pady=(0, 12))

        tk.Label(
            controls_card, text="Target Browser", font=("Segoe UI", 9, "bold"), fg=FG_MUTED, bg=BG_CARD
        ).grid(row=0, column=0, sticky="w")
        tk.Label(
            controls_card, text="Session Mode", font=("Segoe UI", 9, "bold"), fg=FG_MUTED, bg=BG_CARD
        ).grid(row=0, column=1, sticky="w", padx=(16, 0))

        browser_choices = [
            f"{info.display_name}" if info.installed else f"{info.display_name} (Not installed)"
            for info in self.browser_info.values()
        ]
        self.browser_combo = ttk.Combobox(
            controls_card,
            textvariable=self.selected_browser_var,
            values=browser_choices,
            state="readonly",
            width=28,
        )
        self.browser_combo.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.browser_combo.bind("<<ComboboxSelected>>", self._on_browser_changed)

        mode_frame = tk.Frame(controls_card, bg=BG_CARD)
        mode_frame.grid(row=1, column=1, sticky="w", padx=(16, 0), pady=(4, 0))
        tk.Radiobutton(
            mode_frame,
            text="Normal (OS Shortcuts)",
            variable=self.session_mode_var,
            value="normal",
            bg=BG_CARD,
            fg=FG_PRIMARY,
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
            activeforeground=FG_PRIMARY,
            font=("Segoe UI", 9),
        ).pack(side=tk.LEFT, padx=(0, 10))
        tk.Radiobutton(
            mode_frame,
            text="Dedicated (Playwright DOM)",
            variable=self.session_mode_var,
            value="dedicated",
            bg=BG_CARD,
            fg=FG_PRIMARY,
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
            activeforeground=FG_PRIMARY,
            font=("Segoe UI", 9),
        ).pack(side=tk.LEFT)
        controls_card.columnconfigure(0, weight=1)

        # Voice Controls Card (Push-to-Talk + Stop)
        voice_card = tk.Frame(
            container, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=14, pady=14
        )
        voice_card.pack(fill=tk.X, pady=(0, 12))

        btn_row = tk.Frame(voice_card, bg=BG_CARD)
        btn_row.pack(fill=tk.X)

        self.ptt_button = tk.Button(
            btn_row,
            text="Hold to Speak (Push-to-Talk)",
            font=("Segoe UI", 11, "bold"),
            bg=ACCENT_BLUE,
            fg="#0f172a",
            activebackground=ACCENT_BLUE_ACTIVE,
            activeforeground=FG_PRIMARY,
            relief=tk.FLAT,
            padx=18,
            pady=10,
            cursor="hand2",
        )
        self.ptt_button.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        self.ptt_button.bind("<ButtonPress-1>", self._on_ptt_press)
        self.ptt_button.bind("<ButtonRelease-1>", self._on_ptt_release)

        self.stop_button = tk.Button(
            btn_row,
            text="Stop",
            font=("Segoe UI", 11, "bold"),
            bg=ACCENT_RED,
            fg=FG_PRIMARY,
            activebackground=ACCENT_RED_ACTIVE,
            activeforeground=FG_PRIMARY,
            relief=tk.FLAT,
            padx=22,
            pady=10,
            cursor="hand2",
            command=self.on_stop_clicked,
        )
        self.stop_button.pack(side=tk.RIGHT)

        self.mic_status_label = tk.Label(
            voice_card,
            textvariable=self.mic_status_var,
            font=("Segoe UI", 10),
            fg=ACCENT_BLUE,
            bg=BG_CARD,
            anchor="w",
        )
        self.mic_status_label.pack(fill=tk.X, pady=(10, 0))

        # Recognition & Action Display Card
        status_card = tk.Frame(
            container, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=14, pady=12
        )
        status_card.pack(fill=tk.X, pady=(0, 12))

        self._add_info_row(status_card, 0, "Recognized Speech:", self.transcript_var, FG_PRIMARY)
        self._add_info_row(status_card, 1, "Interpreted Action:", self.action_var, ACCENT_BLUE)
        self.exec_value_label = self._add_info_row(
            status_card, 2, "Execution Status:", self.execution_status_var, FG_MUTED
        )
        status_card.columnconfigure(1, weight=1)

        # Recent Command History
        history_card = tk.Frame(
            container, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=14, pady=12
        )
        history_card.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            history_card,
            text="Recent Command History",
            font=("Segoe UI", 9, "bold"),
            fg=FG_MUTED,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 6))

        list_frame = tk.Frame(history_card, bg=BG_INPUT)
        list_frame.pack(fill=tk.BOTH, expand=True)

        scrollbar = tk.Scrollbar(list_frame)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.history_listbox = tk.Listbox(
            list_frame,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            selectbackground=BORDER_COLOR,
            font=("Consolas", 9),
            relief=tk.FLAT,
            highlightthickness=0,
            yscrollcommand=scrollbar.set,
        )
        self.history_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=6, pady=6)
        scrollbar.config(command=self.history_listbox.yview)

    def _add_info_row(
        self, parent: tk.Frame, row: int, label_text: str, var: tk.StringVar, value_color: str
    ) -> tk.Label:
        tk.Label(
            parent,
            text=label_text,
            font=("Segoe UI", 9, "bold"),
            fg=FG_MUTED,
            bg=BG_CARD,
            width=18,
            anchor="nw",
        ).grid(row=row, column=0, sticky="nw", pady=4)
        value_lbl = tk.Label(
            parent,
            textvariable=var,
            font=("Segoe UI", 10),
            fg=value_color,
            bg=BG_CARD,
            anchor="w",
            justify=tk.LEFT,
            wraplength=520,
        )
        value_lbl.grid(row=row, column=1, sticky="ew", pady=4)
        return value_lbl

    def _init_browser_selection(self) -> None:
        if not self._installed_browsers:
            self.selected_browser_var.set("No supported browsers detected")
            self.execution_status_var.set("No supported browser installed (Brave, Chrome, Edge, or Firefox).")
            self.exec_value_label.configure(fg=ACCENT_RED)
            return

        first = self._installed_browsers[0]
        self.selected_browser_var.set(self.browser_info[first].display_name)
        self.text_pipeline.executor.controller.set_active_browser(first)

    def _resolve_browser_from_display(self, display_text: str) -> BrowserName | None:
        for name, info in self.browser_info.items():
            if display_text.startswith(info.display_name):
                return name
        return None

    def _on_browser_changed(self, _event: Any = None) -> None:
        chosen = self._resolve_browser_from_display(self.selected_browser_var.get())
        if chosen is None:
            return
        if not self.browser_info[chosen].installed:
            self.execution_status_var.set(f"{self.browser_info[chosen].display_name} is not installed.")
            self.exec_value_label.configure(fg=ACCENT_RED)
            return
        self.text_pipeline.executor.controller.set_active_browser(chosen)
        self.execution_status_var.set(f"Selected browser: {self.browser_info[chosen].display_name}")
        self.exec_value_label.configure(fg=FG_MUTED)

    def _run_startup_health_check(self) -> None:
        if self._health_check_fn is None:
            return

        def worker() -> None:
            try:
                ok, msg = self._health_check_fn()
            except Exception as exc:
                ok, msg = False, f"Ollama check failed: {exc}"
            self._ui_queue.put(_GuiEvent("health", (ok, msg)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_ptt_press(self, _event: Any = None) -> None:
        self.start_push_to_talk()

    def _on_ptt_release(self, _event: Any = None) -> None:
        self.stop_push_to_talk()

    def start_push_to_talk(self) -> None:
        """Start push-to-talk microphone recording."""
        if self._worker_busy or self._is_listening:
            return
        try:
            self.speech_processor.start_listening()
        except MicrophoneError as exc:
            self.mic_status_var.set("Microphone error")
            self.mic_status_label.configure(fg=ACCENT_RED)
            self.execution_status_var.set(str(exc))
            self.exec_value_label.configure(fg=ACCENT_RED)
            self._append_history("ERROR", str(exc))
            return

        self._is_listening = True
        self.mic_status_var.set("Listening... Release button when finished speaking")
        self.mic_status_label.configure(fg=ACCENT_RED)
        self.ptt_button.configure(bg=ACCENT_RED, fg=FG_PRIMARY, text="Listening...")

    def stop_push_to_talk(self) -> None:
        """Stop recording and process speech -> Ollama -> browser in a worker thread."""
        if not self._is_listening:
            return
        self._is_listening = False
        self._worker_busy = True
        self.ptt_button.configure(bg=ACCENT_BLUE, fg="#0f172a", text="Processing...", state=tk.DISABLED)
        self.mic_status_var.set("Transcribing and interpreting...")
        self.mic_status_label.configure(fg=ACCENT_AMBER)

        mode: SessionMode = "dedicated" if self.session_mode_var.get() == "dedicated" else "normal"

        def worker() -> None:
            try:
                result = self.speech_processor.stop_and_process(session_mode=mode)
                self._ui_queue.put(_GuiEvent("speech_result", result))
            except Exception as exc:
                self._ui_queue.put(_GuiEvent("error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def on_stop_clicked(self) -> None:
        """Cancel active recording or ongoing action execution."""
        self._is_listening = False
        self.speech_processor.cancel()
        self.mic_status_var.set("Stopped by user")
        self.mic_status_label.configure(fg=ACCENT_AMBER)
        self.execution_status_var.set("Stop requested — ongoing operation cancelled.")
        self.exec_value_label.configure(fg=ACCENT_AMBER)
        self.ptt_button.configure(
            bg=ACCENT_BLUE, fg="#0f172a", text="Hold to Speak (Push-to-Talk)", state=tk.NORMAL
        )

    def _schedule_queue_poll(self) -> None:
        self._after_id = self.root.after(50, self.process_pending_events)

    def process_pending_events(self) -> int:
        """Drain thread-safe queue events on the Tkinter main thread."""
        processed = 0
        while True:
            try:
                event = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            processed += 1
            self._handle_event(event)

        if self._after_id is not None:
            self._after_id = self.root.after(50, self.process_pending_events)
        return processed

    def _handle_event(self, event: _GuiEvent) -> None:
        if event.kind == "health":
            ok, msg = event.payload
            self.ollama_status_var.set(msg)
            self.ollama_status_label.configure(fg=ACCENT_GREEN if ok else ACCENT_RED)
            return

        self._worker_busy = False
        self.ptt_button.configure(
            bg=ACCENT_BLUE, fg="#0f172a", text="Hold to Speak (Push-to-Talk)", state=tk.NORMAL
        )
        self.mic_status_var.set("Ready — Hold 'Push to Talk' to speak")
        self.mic_status_label.configure(fg=ACCENT_BLUE)

        if event.kind == "error":
            self.execution_status_var.set(f"Error: {event.payload}")
            self.exec_value_label.configure(fg=ACCENT_RED)
            self._append_history("ERROR", str(event.payload))
            return

        if event.kind == "speech_result":
            self._apply_speech_result(event.payload)

    def _apply_speech_result(self, res: SpeechProcessingResult) -> None:
        self.transcript_var.set(res.transcript if res.transcript else "—")

        interp = res.pipeline_result.interpretation if res.pipeline_result else None
        if isinstance(interp, ActionPlan):
            args_str = ", ".join(f"{k}={v!r}" for k, v in interp.arguments.items())
            self.action_var.set(f"{interp.action}({args_str})")
        elif isinstance(interp, ClarificationRequest):
            self.action_var.set("Clarification requested")
        elif isinstance(interp, UnsupportedRequest):
            self.action_var.set("Unsupported / Out of scope")
        else:
            self.action_var.set("—")

        color_map = {
            "success": ACCENT_GREEN,
            "clarify": ACCENT_AMBER,
            "unsupported": ACCENT_AMBER,
            "empty_audio": ACCENT_AMBER,
            "cancelled": ACCENT_AMBER,
            "error": ACCENT_RED,
        }
        self.execution_status_var.set(res.message)
        self.exec_value_label.configure(fg=color_map.get(res.status, FG_MUTED))

        label = res.transcript if res.transcript else f"[{res.status}]"
        self._append_history(res.status.upper(), f"{label} -> {res.message}")

    def _append_history(self, status: str, detail: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.history_listbox.insert(0, f"[{ts}] [{status}] {detail}")
        if self.history_listbox.size() > 50:
            self.history_listbox.delete(50, tk.END)

    def shutdown(self) -> None:
        """Cancel polling and any active recording when closing the window."""
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        self.speech_processor.cancel()
