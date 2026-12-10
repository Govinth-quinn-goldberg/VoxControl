"""Main Tkinter desktop window for VoxControl (Unified Browser Automation)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
import queue
import threading
import tkinter as tk
from tkinter import simpledialog, ttk
from typing import Any, Callable

from ai.response_validator import (
    ActionPlan,
    ClarificationRequest,
    MultiStepPlan,
    UnsupportedRequest,
)
from browsers.browser_detector import BrowserInfo, BrowserName, BrowserProfileInfo
from core.action_executor import ExecutionResult, MultiStepExecutionResult
from core.command_pipeline import PipelineResult, TextCommandPipeline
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

    kind: str  # "health" | "progress" | "speech_result" | "text_result" | "error"
    payload: Any
    generation_id: int = 0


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
        self._worker_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voxcontrol-worker")
        self._worker_busy = False
        self._is_listening = False
        self._generation_id = 0
        self._after_id: str | None = None

        self._installed_browsers: list[BrowserName] = [
            name for name, info in browser_info.items() if info.installed
        ]
        self._current_profiles: list[BrowserProfileInfo] = []

        self.selected_browser_var = tk.StringVar()
        self.selected_profile_var = tk.StringVar()
        self.text_command_var = tk.StringVar()
        self.mic_status_var = tk.StringVar(value="READY — Click 'Start Speaking' (or Ctrl+M)")
        self.ollama_status_var = tk.StringVar(value="Checking local Ollama...")
        self.active_target_var = tk.StringVar(value="Target: None")
        self.profile_disclosure_var = tk.StringVar(value="")

        self._configure_window()
        self._build_ui()
        self._init_browser_selection()
        self._schedule_queue_poll()
        self._run_startup_health_check()

    def _configure_window(self) -> None:
        self.root.title("VoxControl — Voice Browser Assistant")
        self.root.geometry("820x780")
        self.root.minsize(720, 660)
        self.root.configure(bg=BG_MAIN)
        self.root.bind("<Control-m>", lambda _e: self.toggle_recording())

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TCombobox", fieldbackground=BG_INPUT, background=BG_CARD, foreground=FG_PRIMARY)

    def _make_readonly_text(
        self,
        parent: tk.Widget,
        height: int,
        fg: str = FG_PRIMARY,
        font: tuple[str, int] = ("Segoe UI", 10),
        allow_clear: bool = False,
    ) -> tk.Text:
        """Create a dark-themed, selectable/copyable read-only Text widget."""
        widget = tk.Text(
            parent,
            height=height,
            bg=BG_INPUT,
            fg=fg,
            insertbackground=FG_PRIMARY,
            selectbackground=ACCENT_BLUE_ACTIVE,
            selectforeground=FG_PRIMARY,
            font=font,
            relief=tk.FLAT,
            wrap=tk.WORD,
            padx=8,
            pady=6,
            highlightthickness=1,
            highlightbackground=BORDER_COLOR,
        )

        def on_key(event: tk.Event) -> str | None:
            ctrl = bool(event.state & 0x4)
            key = event.keysym.lower()
            if ctrl and key in {"c", "a"}:
                if key == "a":
                    widget.tag_add("sel", "1.0", "end-1c")
                    return "break"
                return None
            if key in {"left", "right", "up", "down", "home", "end", "prior", "next"}:
                return None
            return "break"

        menu = tk.Menu(widget, tearoff=0, bg=BG_CARD, fg=FG_PRIMARY)
        menu.add_command(label="Copy", command=lambda: self._copy_from_text(widget))
        menu.add_command(label="Select All", command=lambda: widget.tag_add("sel", "1.0", "end-1c"))
        if allow_clear:
            menu.add_separator()
            menu.add_command(label="Clear", command=lambda: self._set_text(widget, ""))

        def show_menu(event: tk.Event) -> None:
            widget.focus_set()
            menu.tk_popup(event.x_root, event.y_root)

        widget.bind("<Key>", on_key)
        widget.bind("<Button-3>", show_menu)
        widget.bind("<Control-a>", lambda _e: (widget.tag_add("sel", "1.0", "end-1c"), "break")[1])
        return widget

    @staticmethod
    def _copy_from_text(widget: tk.Text) -> None:
        try:
            text = widget.get("sel.first", "sel.last")
        except tk.TclError:
            text = widget.get("1.0", "end-1c")
        if text:
            widget.clipboard_clear()
            widget.clipboard_append(text)

    @staticmethod
    def _set_text(widget: tk.Text, value: str, fg: str | None = None) -> None:
        widget.delete("1.0", tk.END)
        if value:
            widget.insert("1.0", value)
        if fg is not None:
            widget.configure(fg=fg)

    @staticmethod
    def _get_text(widget: tk.Text) -> str:
        return widget.get("1.0", "end-1c")

    def _build_ui(self) -> None:
        container = tk.Frame(self.root, bg=BG_MAIN, padx=20, pady=14)
        container.pack(fill=tk.BOTH, expand=True)

        # Header
        header = tk.Frame(container, bg=BG_MAIN)
        header.pack(fill=tk.X, pady=(0, 10))
        tk.Label(
            header, text="VoxControl", font=("Segoe UI", 20, "bold"), fg=FG_PRIMARY, bg=BG_MAIN
        ).pack(side=tk.LEFT)

        self.ollama_status_label = tk.Label(
            header, textvariable=self.ollama_status_var, font=("Segoe UI", 9), fg=FG_MUTED, bg=BG_MAIN
        )
        self.ollama_status_label.pack(side=tk.RIGHT, pady=(6, 0))

        # Unified Browser & Profile Controls Card
        controls_card = tk.Frame(
            container, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=14, pady=10
        )
        controls_card.pack(fill=tk.X, pady=(0, 10))

        tk.Label(
            controls_card, text="Target Browser", font=("Segoe UI", 9, "bold"), fg=FG_MUTED, bg=BG_CARD
        ).grid(row=0, column=0, sticky="w")
        tk.Label(
            controls_card, text="Browser Profile", font=("Segoe UI", 9, "bold"), fg=FG_MUTED, bg=BG_CARD
        ).grid(row=0, column=1, sticky="w", padx=(12, 0))

        browser_choices = [
            f"{info.display_name}" if info.installed else f"{info.display_name} (Not installed)"
            for info in self.browser_info.values()
        ]
        self.browser_combo = ttk.Combobox(
            controls_card, textvariable=self.selected_browser_var, values=browser_choices, state="readonly", width=22
        )
        self.browser_combo.grid(row=1, column=0, sticky="ew", pady=(4, 4))
        self.browser_combo.bind("<<ComboboxSelected>>", self._on_browser_changed)

        profile_row = tk.Frame(controls_card, bg=BG_CARD)
        profile_row.grid(row=1, column=1, sticky="ew", padx=(12, 0), pady=(4, 4))
        self.profile_combo = ttk.Combobox(
            profile_row, textvariable=self.selected_profile_var, state="readonly", width=32
        )
        self.profile_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.profile_combo.bind("<<ComboboxSelected>>", self._on_profile_changed)

        self.refresh_profiles_btn = tk.Button(
            profile_row,
            text="Refresh",
            font=("Segoe UI", 9),
            bg=BORDER_COLOR,
            fg=FG_PRIMARY,
            relief=tk.FLAT,
            padx=8,
            pady=3,
            cursor="hand2",
            command=self.refresh_profiles,
        )
        self.refresh_profiles_btn.pack(side=tk.LEFT, padx=(0, 6))

        self.new_profile_btn = tk.Button(
            profile_row,
            text="+ New Profile",
            font=("Segoe UI", 9),
            bg=BORDER_COLOR,
            fg=FG_PRIMARY,
            relief=tk.FLAT,
            padx=8,
            pady=3,
            cursor="hand2",
            command=self._on_create_profile,
        )
        self.new_profile_btn.pack(side=tk.LEFT)

        tk.Label(
            controls_card,
            textvariable=self.active_target_var,
            font=("Segoe UI", 9),
            fg=ACCENT_BLUE,
            bg=BG_CARD,
            anchor="w",
        ).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        tk.Label(
            controls_card,
            textvariable=self.profile_disclosure_var,
            font=("Segoe UI", 8),
            fg=ACCENT_AMBER,
            bg=BG_CARD,
            anchor="w",
            wraplength=740,
            justify=tk.LEFT,
        ).grid(row=3, column=0, columnspan=2, sticky="ew")
        controls_card.columnconfigure(1, weight=1)

        # Voice & Text Command Card
        voice_card = tk.Frame(
            container, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=14, pady=12
        )
        voice_card.pack(fill=tk.X, pady=(0, 10))

        btn_row = tk.Frame(voice_card, bg=BG_CARD)
        btn_row.pack(fill=tk.X)

        self.mic_button = tk.Button(
            btn_row,
            text="Start Speaking (Click to Toggle)",
            font=("Segoe UI", 11, "bold"),
            bg=ACCENT_BLUE,
            fg="#0f172a",
            activebackground=ACCENT_BLUE_ACTIVE,
            activeforeground=FG_PRIMARY,
            relief=tk.FLAT,
            padx=18,
            pady=10,
            cursor="hand2",
            command=self.toggle_recording,
        )
        self.mic_button.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))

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
            font=("Segoe UI", 10, "bold"),
            fg=ACCENT_BLUE,
            bg=BG_CARD,
            anchor="w",
        )
        self.mic_status_label.pack(fill=tk.X, pady=(8, 6))

        # Optional Text Command Row
        text_row = tk.Frame(voice_card, bg=BG_CARD)
        text_row.pack(fill=tk.X)
        self.text_entry = tk.Entry(
            text_row,
            textvariable=self.text_command_var,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            font=("Segoe UI", 10),
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=BORDER_COLOR,
        )
        self.text_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=5, padx=(0, 8))
        self.text_entry.bind("<Return>", lambda _e: self.submit_text_command())

        self.run_text_btn = tk.Button(
            text_row,
            text="Run Text Command",
            font=("Segoe UI", 9, "bold"),
            bg=BORDER_COLOR,
            fg=FG_PRIMARY,
            relief=tk.FLAT,
            padx=12,
            pady=5,
            cursor="hand2",
            command=self.submit_text_command,
        )
        self.run_text_btn.pack(side=tk.RIGHT)

        # Selectable & Copyable Status/Plan Card
        status_card = tk.Frame(
            container, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=14, pady=10
        )
        status_card.pack(fill=tk.X, pady=(0, 10))

        tk.Label(status_card, text="Recognized Speech / Command:", font=("Segoe UI", 9, "bold"), fg=FG_MUTED, bg=BG_CARD).pack(
            anchor="w"
        )
        self.transcript_text = self._make_readonly_text(status_card, height=2, fg=FG_PRIMARY)
        self.transcript_text.pack(fill=tk.X, pady=(2, 6))

        tk.Label(
            status_card, text="Interpreted Plan & Live Step Progress:", font=("Segoe UI", 9, "bold"), fg=FG_MUTED, bg=BG_CARD
        ).pack(anchor="w")
        self.plan_text = self._make_readonly_text(status_card, height=5, fg=ACCENT_BLUE, font=("Consolas", 9))
        self.plan_text.pack(fill=tk.X, pady=(2, 6))

        tk.Label(
            status_card, text="Execution Results / Errors:", font=("Segoe UI", 9, "bold"), fg=FG_MUTED, bg=BG_CARD
        ).pack(anchor="w")
        self.status_text = self._make_readonly_text(status_card, height=2, fg=FG_MUTED)
        self.status_text.pack(fill=tk.X, pady=(2, 0))

        # Selectable & Copyable History Card
        history_card = tk.Frame(
            container, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=14, pady=10
        )
        history_card.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            history_card,
            text="Recent Command History (Drag-select, Ctrl+A, Ctrl+C, or Right-click)",
            font=("Segoe UI", 9, "bold"),
            fg=FG_MUTED,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 4))

        self.history_text = self._make_readonly_text(
            history_card, height=5, fg=FG_PRIMARY, font=("Consolas", 9), allow_clear=True
        )
        self.history_text.pack(fill=tk.BOTH, expand=True)

    def _init_browser_selection(self) -> None:
        if not self._installed_browsers:
            self.selected_browser_var.set("No supported browsers detected")
            self._set_text(
                self.status_text,
                "No supported browser installed (Brave, Chrome, Edge, or Firefox).",
                ACCENT_RED,
            )
            return

        first = self._installed_browsers[0]
        self.selected_browser_var.set(self.browser_info[first].display_name)
        self.text_pipeline.executor.controller.set_active_browser(first)
        self._refresh_profiles_for_browser(first)

    def refresh_profiles(self) -> None:
        """Re-scan profiles for the currently selected browser."""
        active = self.text_pipeline.executor.controller.active_browser
        if active is not None:
            self._refresh_profiles_for_browser(active)
            self._set_text(self.status_text, f"Refreshed profiles for {self.browser_info[active].display_name}.", FG_MUTED)

    def _refresh_profiles_for_browser(self, browser_name: BrowserName) -> None:
        launcher = self.text_pipeline.executor.controller.launcher
        self._current_profiles = launcher.detector.list_profiles(
            browser_name, voxcontrol_profile_root=launcher.profile_root
        )
        names = [p.display_name for p in self._current_profiles]
        self.profile_combo.configure(values=names)
        if self._current_profiles:
            self.selected_profile_var.set(names[0])
            self._apply_profile_selection(self._current_profiles[0])

    def _apply_profile_selection(self, profile: BrowserProfileInfo) -> None:
        controller = self.text_pipeline.executor.controller
        controller.set_active_profile(profile)
        display_browser = self.browser_info[profile.browser].display_name
        self.active_target_var.set(f"Active Target: {display_browser}  |  Profile: {profile.display_name}")
        if profile.profile_type == "existing":
            if profile.browser in {"chrome", "edge", "brave"}:
                self.profile_disclosure_var.set(
                    f"Existing {display_browser} profile ({profile.display_name}): may contain logged-in accounts "
                    "& sensitive data. VoxControl activates or opens this profile without copying cookies or passwords."
                )
            else:
                self.profile_disclosure_var.set(
                    f"Existing Firefox profile ({profile.display_name}): may contain logged-in accounts "
                    f"& sensitive data. Close {display_browser} first if locked."
                )
        else:
            self.profile_disclosure_var.set("")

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
            self._set_text(self.status_text, f"{self.browser_info[chosen].display_name} is not installed.", ACCENT_RED)
            return
        self.text_pipeline.executor.controller.set_active_browser(chosen)
        self._refresh_profiles_for_browser(chosen)
        self._set_text(self.status_text, f"Selected browser: {self.browser_info[chosen].display_name}", FG_MUTED)

    def _on_profile_changed(self, _event: Any = None) -> None:
        selected = self.selected_profile_var.get()
        for p in self._current_profiles:
            if p.display_name == selected:
                self._apply_profile_selection(p)
                return

    def _on_create_profile(self) -> None:
        active = self.text_pipeline.executor.controller.active_browser
        if active is None:
            return
        name = simpledialog.askstring(
            "New Isolated Profile",
            f"Enter a name for the new {self.browser_info[active].display_name} profile\n"
            "(letters, numbers, '-' or '_', max 32 chars):",
            parent=self.root,
        )
        if not name:
            return
        try:
            created = self.text_pipeline.executor.controller.launcher.create_voxcontrol_profile(active, name)
        except ValueError as exc:
            self._set_text(self.status_text, str(exc), ACCENT_RED)
            return
        self._refresh_profiles_for_browser(active)
        self.selected_profile_var.set(created.display_name)
        self._apply_profile_selection(created)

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

    def toggle_recording(self) -> None:
        """Click-to-toggle recording: start on first click, stop & process on second click."""
        if self._worker_busy:
            return
        if not self._is_listening:
            self.start_recording()
        else:
            self.stop_recording()

    def start_recording(self) -> None:
        """Start microphone recording in toggle mode."""
        if self._worker_busy or self._is_listening:
            return
        try:
            self.speech_processor.start_listening()
        except MicrophoneError as exc:
            self.mic_status_var.set("ERROR — Microphone unavailable")
            self.mic_status_label.configure(fg=ACCENT_RED)
            self._set_text(self.status_text, str(exc), ACCENT_RED)
            self._append_history("ERROR", str(exc))
            return

        self._is_listening = True
        self.mic_status_var.set("LISTENING / RECORDING — Click button again to stop and run")
        self.mic_status_label.configure(fg=ACCENT_RED)
        self.mic_button.configure(bg=ACCENT_RED, fg=FG_PRIMARY, text="Stop Recording & Run")

    def stop_recording(self) -> None:
        """Stop recording and process speech -> Ollama -> browser in a background thread."""
        if not self._is_listening:
            return
        self._is_listening = False
        self._set_processing_state("PROCESSING — Transcribing, interpreting, and executing...")
        gen_id = self._generation_id

        def on_progress(step_idx: int, total: int, step_plan: ActionPlan, step_res: ExecutionResult | None) -> None:
            self._ui_queue.put(
                _GuiEvent("progress", (step_idx, total, step_plan, step_res), generation_id=gen_id)
            )

        def worker() -> None:
            try:
                result = self.speech_processor.stop_and_process(progress_callback=on_progress)
                self._ui_queue.put(_GuiEvent("speech_result", result, generation_id=gen_id))
            except Exception as exc:
                self._ui_queue.put(_GuiEvent("error", str(exc), generation_id=gen_id))

        self._worker_executor.submit(worker)

    def submit_text_command(self) -> None:
        """Run an optional typed natural-language command through TextCommandPipeline."""
        if self._worker_busy or self._is_listening:
            return
        cmd = self.text_command_var.get().strip()
        if not cmd:
            return
        self.text_pipeline.executor.reset_stop()
        self._set_processing_state("PROCESSING — Interpreting and executing text command...")
        self._set_text(self.transcript_text, cmd, FG_PRIMARY)
        gen_id = self._generation_id

        def on_progress(step_idx: int, total: int, step_plan: ActionPlan, step_res: ExecutionResult | None) -> None:
            self._ui_queue.put(
                _GuiEvent("progress", (step_idx, total, step_plan, step_res), generation_id=gen_id)
            )

        def worker() -> None:
            try:
                result = self.text_pipeline.handle_text(cmd, progress_callback=on_progress)
                self._ui_queue.put(_GuiEvent("text_result", result, generation_id=gen_id))
            except Exception as exc:
                self._ui_queue.put(_GuiEvent("error", str(exc), generation_id=gen_id))

        self._worker_executor.submit(worker)

    def _set_processing_state(self, status_msg: str) -> None:
        self._worker_busy = True
        self.mic_button.configure(bg=ACCENT_BLUE, fg="#0f172a", text="Processing...", state=tk.DISABLED)
        self.run_text_btn.configure(state=tk.DISABLED)
        self.mic_status_var.set(status_msg)
        self.mic_status_label.configure(fg=ACCENT_AMBER)
        self._set_text(self.plan_text, "Planning steps...", ACCENT_AMBER)

    def on_stop_clicked(self) -> None:
        """Cancel active recording, processing, or multi-step execution."""
        self._is_listening = False
        self._generation_id += 1
        self.speech_processor.cancel()
        self.mic_status_var.set("STOPPED — Cancelled by user")
        self.mic_status_label.configure(fg=ACCENT_AMBER)
        self._set_text(self.status_text, "Stop requested — ongoing operation cancelled.", ACCENT_AMBER)
        if self._worker_busy:
            self.mic_button.configure(bg=ACCENT_BLUE, fg="#0f172a", text="Stopping...", state=tk.DISABLED)
        else:
            self.mic_button.configure(
                bg=ACCENT_BLUE, fg="#0f172a", text="Start Speaking (Click to Toggle)", state=tk.NORMAL
            )
            self.run_text_btn.configure(state=tk.NORMAL)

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

        if event.kind == "progress":
            if event.generation_id != self._generation_id:
                return
            idx, total, step_plan, step_res = event.payload
            args_str = ", ".join(f"{k}={v!r}" for k, v in step_plan.arguments.items())
            if step_res is None:
                line = f"Step {idx}/{total} — {step_plan.action}({args_str}): RUNNING..."
                if idx == 1:
                    self._set_text(self.plan_text, line, ACCENT_BLUE)
                else:
                    existing = self._get_text(self.plan_text)
                    self._set_text(self.plan_text, f"{existing}\n{line}", ACCENT_BLUE)
            else:
                tag = "SUCCESS" if step_res.success else f"FAILED ({step_res.status})"
                existing_lines = self._get_text(self.plan_text).splitlines()
                if existing_lines:
                    existing_lines[-1] = f"Step {idx}/{total} — {step_plan.action}({args_str}): {tag}"
                self._set_text(self.plan_text, "\n".join(existing_lines), ACCENT_BLUE)
            return

        self._worker_busy = False
        self.mic_button.configure(
            bg=ACCENT_BLUE, fg="#0f172a", text="Start Speaking (Click to Toggle)", state=tk.NORMAL
        )
        self.run_text_btn.configure(state=tk.NORMAL)
        if event.generation_id != self._generation_id:
            return
        self.mic_status_var.set("READY — Click 'Start Speaking' (or Ctrl+M)")
        self.mic_status_label.configure(fg=ACCENT_BLUE)

        if event.kind == "error":
            self._set_text(self.status_text, f"Error: {event.payload}", ACCENT_RED)
            self._append_history("ERROR", str(event.payload))
            return

        if event.kind == "speech_result":
            res: SpeechProcessingResult = event.payload
            self._apply_pipeline_display(res.transcript, res.status, res.message, res.pipeline_result)
        elif event.kind == "text_result":
            pres: PipelineResult = event.payload
            self._apply_pipeline_display(pres.user_text, pres.status, pres.message, pres)

    def _apply_pipeline_display(
        self,
        transcript: str,
        status: str,
        message: str,
        pipeline_result: PipelineResult | None,
    ) -> None:
        self._set_text(self.transcript_text, transcript if transcript else "—", FG_PRIMARY)

        interp = pipeline_result.interpretation if pipeline_result else None
        execution = pipeline_result.execution if pipeline_result else None

        if isinstance(interp, MultiStepPlan) and isinstance(execution, MultiStepExecutionResult):
            lines = []
            for sr in execution.step_results:
                tag = "SUCCESS" if sr.result.success else sr.result.status.upper()
                lines.append(f"Step {sr.step_index}/{sr.total_steps} — {sr.action}: {tag} ({sr.result.message})")
            if len(execution.step_results) < len(interp.steps):
                for rem_idx in range(len(execution.step_results) + 1, len(interp.steps) + 1):
                    rem = interp.steps[rem_idx - 1]
                    lines.append(f"Step {rem_idx}/{len(interp.steps)} — {rem.action}: SKIPPED")
            self._set_text(self.plan_text, "\n".join(lines), ACCENT_BLUE)
        elif isinstance(interp, ActionPlan):
            args_str = ", ".join(f"{k}={v!r}" for k, v in interp.arguments.items())
            self._set_text(self.plan_text, f"Step 1/1 — {interp.action}({args_str}): {status.upper()}", ACCENT_BLUE)
        elif isinstance(interp, ClarificationRequest):
            self._set_text(self.plan_text, f"Clarification needed: {interp.question}", ACCENT_AMBER)
        elif isinstance(interp, UnsupportedRequest):
            self._set_text(self.plan_text, f"Unsupported: {interp.reason}", ACCENT_AMBER)
        else:
            self._set_text(self.plan_text, "—", FG_MUTED)

        color_map = {
            "success": ACCENT_GREEN,
            "partial_failure": ACCENT_RED,
            "clarify": ACCENT_AMBER,
            "unsupported": ACCENT_AMBER,
            "empty_audio": ACCENT_AMBER,
            "cancelled": ACCENT_AMBER,
            "error": ACCENT_RED,
        }
        self._set_text(self.status_text, f"FINAL STATUS: {status.upper()} — {message}", color_map.get(status, FG_MUTED))

        label = transcript if transcript else f"[{status}]"
        self._append_history(status.upper(), f"{label} -> {message}")

    def _append_history(self, status: str, detail: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        entry = f"[{ts}] [{status}] {detail}"
        existing = self._get_text(self.history_text)
        combined = f"{entry}\n{existing}" if existing else entry
        lines = combined.splitlines()[:50]
        self._set_text(self.history_text, "\n".join(lines), FG_PRIMARY)

    def shutdown(self) -> None:
        """Cancel polling, active recording, and worker executor when closing."""
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        self.speech_processor.cancel()
        try:
            self._worker_executor.submit(
                self.text_pipeline.executor.controller.close_all_sessions
            )
            self._worker_executor.shutdown(wait=False, cancel_futures=False)
        except Exception:
            pass
