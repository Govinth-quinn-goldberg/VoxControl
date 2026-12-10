"""Tests for browser detection, launching, session modes, and error handling."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from browsers.browser_detector import BROWSER_SPECS, BrowserDetector, BrowserInfo
from browsers.browser_launcher import (
    BrowserLaunchError,
    BrowserLauncher,
    BrowserNotInstalledError,
    DebuggingPortInUseError,
    InvalidBrowserExecutableError,
    InvalidCdpPortError,
    UnsupportedBrowserError,
    validate_cdp_port,
)


def _create_fake_exe(tmp_path: Path, rel_path: str) -> Path:
    exe = tmp_path / rel_path
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text("fake-exe", encoding="utf-8")
    return exe


def test_detect_all_four_browsers_via_registry_and_standard_paths(tmp_path: Path) -> None:
    brave_exe = _create_fake_exe(tmp_path, r"LocalAppData\BraveSoftware\Brave-Browser\Application\brave.exe")
    chrome_exe = _create_fake_exe(tmp_path, r"Reg\chrome.exe")
    edge_exe = _create_fake_exe(tmp_path, r"ProgramFilesX86\Microsoft\Edge\Application\msedge.exe")
    firefox_exe = _create_fake_exe(tmp_path, r"Reg\firefox.exe")

    def fake_registry(exe_name: str) -> list[tuple[str, str]]:
        mapping = {
            "chrome.exe": [("registry:HKLM", str(chrome_exe))],
            "firefox.exe": [("registry:HKLM", str(firefox_exe))],
        }
        return mapping.get(exe_name, [])

    env = {
        "ProgramFiles": str(tmp_path / "ProgramFiles"),
        "ProgramFiles(x86)": str(tmp_path / "ProgramFilesX86"),
        "LocalAppData": str(tmp_path / "LocalAppData"),
    }
    detector = BrowserDetector(registry_reader=fake_registry, which_fn=lambda _: None, environ=env)
    results = detector.detect_all()

    assert set(results.keys()) == {"brave", "chrome", "edge", "firefox"}
    assert results["brave"].installed is True
    assert results["brave"].executable_path == brave_exe
    assert results["brave"].detection_source == "standard_path"

    assert results["chrome"].installed is True
    assert results["chrome"].executable_path == chrome_exe
    assert results["chrome"].detection_source == "registry:HKLM"

    assert results["edge"].installed is True
    assert results["edge"].executable_path == edge_exe
    assert results["edge"].detection_source == "standard_path"

    assert results["firefox"].installed is True
    assert results["firefox"].executable_path == firefox_exe
    assert results["firefox"].detection_source == "registry:HKLM"


def test_missing_browser_and_invalid_executable_paths(tmp_path: Path) -> None:
    missing_path = tmp_path / "nonexistent" / "brave.exe"
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKCU", str(missing_path))] if exe == "brave.exe" else [],
        which_fn=lambda _: None,
        environ={"ProgramFiles": str(tmp_path), "ProgramFiles(x86)": str(tmp_path), "LocalAppData": str(tmp_path)},
    )

    brave = detector.detect_browser("brave")
    assert brave.installed is False
    assert brave.executable_path is None
    assert brave.error is not None
    assert "invalid candidate" in brave.error.lower()

    launcher = BrowserLauncher(detector=detector, profile_root=tmp_path / "profiles")
    with pytest.raises(BrowserNotInstalledError):
        launcher.launch("brave", session_mode="normal")


def test_invalid_executable_rejected_even_if_detector_reports_installed(tmp_path: Path) -> None:
    bad_dir = tmp_path / "not_a_file"
    bad_dir.mkdir()

    class BadDetector(BrowserDetector):
        def detect_browser(self, name: str) -> BrowserInfo:
            return BrowserInfo(
                name="chrome",
                display_name="Google Chrome",
                engine_family="chromium",
                installed=True,
                executable_path=bad_dir,
            )

    launcher = BrowserLauncher(detector=BadDetector(), profile_root=tmp_path / "profiles")
    with pytest.raises(InvalidBrowserExecutableError):
        launcher.launch("chrome", session_mode="normal")


def test_active_browser_resolution_does_not_default_to_chrome(tmp_path: Path) -> None:
    edge_exe = _create_fake_exe(tmp_path, "msedge.exe")
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(edge_exe))] if exe == "msedge.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    launched_cmds: list[list[str]] = []

    def fake_popen(cmd: list[str]):
        launched_cmds.append(cmd)
        return SimpleNamespace(pid=4321)

    launcher = BrowserLauncher(detector=detector, profile_root=tmp_path / "profiles", popen_fn=fake_popen)

    with pytest.raises(UnsupportedBrowserError):
        launcher.launch("active", active_browser=None)

    res = launcher.launch("active", session_mode="normal", active_browser="edge")
    assert res.browser == "edge"
    assert res.supports_dom is False
    assert launched_cmds == [[str(edge_exe)]]


@pytest.mark.parametrize(
    "browser_name, expected_port",
    [("chrome", 9222), ("edge", 9223), ("brave", 9224)],
)
def test_dedicated_chromium_sessions_use_isolated_profile_and_cdp_port(
    tmp_path: Path, browser_name: str, expected_port: int
) -> None:
    exe_name = BROWSER_SPECS[browser_name].executable_name  # type: ignore[index]
    fake_exe = _create_fake_exe(tmp_path, exe_name)
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(fake_exe))] if exe == exe_name else [],
        which_fn=lambda _: None,
        environ={},
    )
    launched_cmds: list[list[str]] = []

    def fake_popen(cmd: list[str]):
        launched_cmds.append(cmd)
        return SimpleNamespace(pid=9999)

    profile_root = tmp_path / "profiles"
    launcher = BrowserLauncher(
        detector=detector,
        profile_root=profile_root,
        popen_fn=fake_popen,
        port_in_use_fn=lambda _: False,
        cdp_probe_fn=lambda url: {"webSocketDebuggerUrl": f"{url}/devtools/browser/test"},
    )

    res = launcher.launch(browser_name, session_mode="dedicated")
    assert res.session_mode == "dedicated"
    assert res.supports_dom is True
    assert res.playwright_managed is False
    assert res.cdp_port == expected_port
    assert res.cdp_url == f"http://127.0.0.1:{expected_port}"
    assert res.profile_dir == (profile_root / browser_name).resolve()
    assert res.profile_dir.is_dir()

    cmd = launched_cmds[0]
    assert cmd[0] == str(fake_exe)
    assert f"--user-data-dir={res.profile_dir}" in cmd
    assert f"--remote-debugging-port={expected_port}" in cmd


def test_dedicated_firefox_uses_playwright_managed_isolated_session(tmp_path: Path) -> None:
    firefox_exe = _create_fake_exe(tmp_path, "firefox.exe")
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(firefox_exe))] if exe == "firefox.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    called_profiles: list[Path] = []

    def fake_fx_launcher(profile_dir: Path):
        called_profiles.append(profile_dir)
        return {"context": "mock-fx-context"}

    profile_root = tmp_path / "profiles"
    launcher = BrowserLauncher(
        detector=detector,
        profile_root=profile_root,
        firefox_session_launcher=fake_fx_launcher,
    )

    res = launcher.launch("firefox", session_mode="dedicated")
    assert res.browser == "firefox"
    assert res.session_mode == "dedicated"
    assert res.playwright_managed is True
    assert res.supports_dom is True
    assert res.cdp_port is None
    assert res.cdp_url is None
    assert res.profile_dir == (profile_root / "firefox").resolve()
    assert called_profiles == [res.profile_dir]
    assert "separate from your existing firefox session" in res.message.lower()


def test_debugging_port_conflict_and_launch_failures(tmp_path: Path) -> None:
    chrome_exe = _create_fake_exe(tmp_path, "chrome.exe")
    firefox_exe = _create_fake_exe(tmp_path, "firefox.exe")

    def fake_registry(exe_name: str):
        if exe_name == "chrome.exe":
            return [("registry:HKLM", str(chrome_exe))]
        if exe_name == "firefox.exe":
            return [("registry:HKLM", str(firefox_exe))]
        return []

    detector = BrowserDetector(registry_reader=fake_registry, which_fn=lambda _: None, environ={})

    # Occupied CDP port
    port_conflict_launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        port_in_use_fn=lambda port: port == 9222,
    )
    with pytest.raises(DebuggingPortInUseError):
        port_conflict_launcher.launch("chrome", session_mode="dedicated")

    # Popen OSError
    def failing_popen(cmd: list[str]):
        raise OSError("Access denied")

    failing_launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=failing_popen,
        port_in_use_fn=lambda _: False,
    )
    with pytest.raises(BrowserLaunchError):
        failing_launcher.launch("chrome", session_mode="normal")
    with pytest.raises(BrowserLaunchError):
        failing_launcher.launch("chrome", session_mode="dedicated")

    # Firefox Playwright failure
    def failing_fx(profile_dir: Path):
        raise RuntimeError("Playwright Firefox binary not installed")

    fx_fail_launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        firefox_session_launcher=failing_fx,
    )
    with pytest.raises(BrowserLaunchError):
        fx_fail_launcher.launch("firefox", session_mode="dedicated")


def test_host_detection_runs_without_assuming_brave_is_installed() -> None:
    detector = BrowserDetector()
    all_browsers = detector.detect_all()
    assert set(all_browsers.keys()) == {"brave", "chrome", "edge", "firefox"}
    for name, info in all_browsers.items():
        assert info.name == name
        if info.installed:
            assert info.executable_path is not None
            assert info.executable_path.is_file()
        else:
            assert info.executable_path is None
            assert info.error is not None


@pytest.mark.parametrize("valid_port", [1024, 9222, 65535])
def test_validate_cdp_port_accepts_valid_ports(valid_port: int) -> None:
    assert validate_cdp_port(valid_port) == valid_port


@pytest.mark.parametrize(
    "invalid_port",
    [True, False, "9222", 9222.5, -1, 0, 80, 1023, 65536, 100000],
)
def test_validate_cdp_port_rejects_invalid_values(invalid_port) -> None:
    with pytest.raises(InvalidCdpPortError):
        validate_cdp_port(invalid_port)


def test_occupied_cdp_port_never_launches_or_attaches(tmp_path: Path) -> None:
    chrome_exe = _create_fake_exe(tmp_path, "chrome.exe")
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(chrome_exe))] if exe == "chrome.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    popen_called = False
    probe_called = False

    def fake_popen(cmd: list[str]):
        nonlocal popen_called
        popen_called = True
        return SimpleNamespace(pid=1111)

    def fake_probe(url: str):
        nonlocal probe_called
        probe_called = True
        return {"webSocketDebuggerUrl": "ws://external"}

    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=fake_popen,
        port_in_use_fn=lambda port: port == 9555,
        cdp_probe_fn=fake_probe,
    )

    with pytest.raises(DebuggingPortInUseError):
        launcher.launch("chrome", session_mode="dedicated", cdp_port=9555)
    assert popen_called is False
    assert probe_called is False


def test_failed_cdp_ownership_cleans_up_only_launched_process(tmp_path: Path) -> None:
    chrome_exe = _create_fake_exe(tmp_path, "chrome.exe")
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(chrome_exe))] if exe == "chrome.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )

    class FakeProc:
        def __init__(self, exit_code=None) -> None:
            self.pid = 2222
            self.exit_code = exit_code
            self.terminated = False

        def poll(self):
            return self.exit_code

        def terminate(self) -> None:
            self.terminated = True

    # Case 1: Timeout waiting for CDP endpoint -> terminates only the launched process
    timeout_proc = FakeProc(exit_code=None)
    timeout_launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda _: timeout_proc,
        port_in_use_fn=lambda _: False,
        cdp_probe_fn=lambda _: None,
        cdp_startup_timeout=0.05,
    )
    with pytest.raises(BrowserLaunchError):
        timeout_launcher.launch("chrome", session_mode="dedicated", cdp_port=9333)
    assert timeout_proc.terminated is True

    # Case 2: Launched process exited early (e.g. delegated to an existing browser) -> refuses to attach
    exited_proc = FakeProc(exit_code=0)
    early_exit_launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda _: exited_proc,
        port_in_use_fn=lambda _: False,
        cdp_probe_fn=lambda _: {"webSocketDebuggerUrl": "ws://existing-other-browser"},
        cdp_startup_timeout=0.05,
    )
    with pytest.raises(BrowserLaunchError):
        early_exit_launcher.launch("chrome", session_mode="dedicated", cdp_port=9334)
    assert exited_proc.terminated is False


# ============================================================================
# Stage 4: Command Mapping, Action Executor, Focus Checks & Browser Actions
# ============================================================================

from ai.response_validator import ActionPlan, ClarificationRequest, validate_response
from browsers.browser_actions import (
    BrowserActions,
    ForegroundWindowInfo,
    UnsafeFieldError,
    UnsupportedCapabilityError,
    WindowFocusError,
)
from browsers.browser_controller import BrowserController
from core.action_executor import ActionExecutor
from core.command_mapper import CommandMapper, CommandMappingError


class _MockInputBackend:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def hotkey(self, *keys: str) -> None:
        self.events.append(("hotkey", keys))

    def write(self, text: str) -> None:
        self.events.append(("write", text))

    def press(self, key: str) -> None:
        self.events.append(("press", key))

    def scroll(self, clicks: int) -> None:
        self.events.append(("scroll", clicks))


class _MockLocator:
    def __init__(self, count_val: int, clicked: list[int]) -> None:
        self._count = count_val
        self._clicked = clicked

    def count(self) -> int:
        return self._count

    def nth(self, idx: int):
        clicked = self._clicked

        class _Item:
            def click(self, timeout: int | None = None) -> None:
                clicked.append(idx)

        return _Item()


class _MockPage:
    def __init__(self, field_meta=None, result_count: int = 5) -> None:
        self.calls: list[tuple] = []
        self.field_meta = field_meta
        self.result_count = result_count
        self.clicked_results: list[int] = []
        self.keyboard = SimpleNamespace(type=lambda text: self.calls.append(("type", text)))
        self.mouse = SimpleNamespace(wheel=lambda dx, dy: self.calls.append(("wheel", dx, dy)))

    def goto(self, url: str, timeout: int | None = None) -> None:
        self.calls.append(("goto", url))

    def go_back(self, timeout: int | None = None) -> None:
        self.calls.append(("go_back",))

    def go_forward(self, timeout: int | None = None) -> None:
        self.calls.append(("go_forward",))

    def reload(self, timeout: int | None = None) -> None:
        self.calls.append(("reload",))

    def close(self) -> None:
        self.calls.append(("close",))
        if hasattr(self, "_ctx") and self in self._ctx.pages and len(self._ctx.pages) > 1:
            self._ctx.pages.remove(self)

    def bring_to_front(self) -> None:
        self.calls.append(("bring_to_front",))

    def evaluate(self, script: str):
        return self.field_meta

    def locator(self, selector: str):
        return _MockLocator(self.result_count, self.clicked_results)


class _MockContext:
    def __init__(self, page: _MockPage) -> None:
        page._ctx = self
        self.pages = [page]
        self.new_pages_created = 0

    def new_page(self):
        self.new_pages_created += 1
        p = _MockPage()
        p._ctx = self
        self.pages.append(p)
        return p


def _make_stage4_setup(tmp_path: Path, fg_process: str = "chrome.exe", page: _MockPage | None = None):
    chrome_exe = _create_fake_exe(tmp_path, "chrome.exe")
    firefox_exe = _create_fake_exe(tmp_path, "firefox.exe")

    def fake_registry(exe_name: str):
        if exe_name == "chrome.exe":
            return [("registry:HKLM", str(chrome_exe))]
        if exe_name == "firefox.exe":
            return [("registry:HKLM", str(firefox_exe))]
        return []

    detector = BrowserDetector(registry_reader=fake_registry, which_fn=lambda _: None, environ={})
    mock_page = page or _MockPage()
    mock_ctx = _MockContext(mock_page)

    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=1001, poll=lambda: None),
        port_in_use_fn=lambda _: False,
        cdp_probe_fn=lambda url: {"webSocketDebuggerUrl": f"{url}/devtools/browser/1"},
        firefox_session_launcher=lambda p: {"context": mock_ctx},
    )

    input_backend = _MockInputBackend()
    cdp_stopped = {"count": 0}

    def fake_cdp_connect(cdp_url: str):
        return {
            "playwright": SimpleNamespace(stop=lambda: cdp_stopped.__setitem__("count", cdp_stopped["count"] + 1)),
            "browser": SimpleNamespace(contexts=[mock_ctx]),
        }

    actions = BrowserActions(
        foreground_inspector=lambda: ForegroundWindowInfo(hwnd=1, process_name=fg_process, title="Browser"),
        input_backend=input_backend,
        cdp_connector=fake_cdp_connect,
    )
    controller = BrowserController(launcher=launcher, actions=actions)
    executor = ActionExecutor(controller=controller, mapper=CommandMapper())
    return executor, controller, input_backend, mock_page, mock_ctx


def test_command_mapper_rejects_raw_llm_output_and_invalid_arguments() -> None:
    mapper = CommandMapper()

    # Raw string / dict / ClarificationRequest rejected
    for bad_input in [
        '{"status": "action", "action": "refresh_page", "arguments": {}}',
        {"action": "refresh_page", "arguments": {}},
        ClarificationRequest(question="Which browser?"),
    ]:
        with pytest.raises(CommandMappingError):
            mapper.map_action(bad_input)

    # Unknown / out-of-scope action rejected
    with pytest.raises(CommandMappingError):
        mapper.map_action(
            ActionPlan(
                action="purchase_item",
                arguments={},
                requires_dom=False,
                requires_field_safety_check=False,
            )
        )

    # Missing required argument rejected
    with pytest.raises(CommandMappingError):
        mapper.map_action(
            ActionPlan(
                action="search_web",
                arguments={"engine": "google"},
                requires_dom=False,
                requires_field_safety_check=False,
            )
        )

    # Unsafe URL rejected
    with pytest.raises(CommandMappingError):
        mapper.map_action(
            ActionPlan(
                action="navigate_to",
                arguments={"url": "javascript:alert(1)"},
                requires_dom=False,
                requires_field_safety_check=False,
            )
        )


def test_normal_mode_executes_all_supported_actions_with_focus_check(tmp_path: Path) -> None:
    executor, controller, input_backend, _, _ = _make_stage4_setup(tmp_path, fg_process="chrome.exe")

    # Launch Chrome in normal mode
    r_launch = executor.execute(validate_response({"status": "action", "action": "launch_browser", "arguments": {"browser": "chrome"}}), session_mode="normal")
    assert r_launch.success is True
    assert controller.active_browser == "chrome"

    os_actions = [
        {"action": "new_tab", "arguments": {}},
        {"action": "switch_tab", "arguments": {"direction": "next"}},
        {"action": "switch_tab", "arguments": {"direction": "previous"}},
        {"action": "close_tab", "arguments": {}},
        {"action": "navigate_back", "arguments": {}},
        {"action": "navigate_forward", "arguments": {}},
        {"action": "refresh_page", "arguments": {}},
        {"action": "bookmark_page", "arguments": {}},
        {"action": "scroll_page", "arguments": {"direction": "down", "amount": "small"}},
        {"action": "navigate_to", "arguments": {"url": "github.com"}},
        {"action": "search_web", "arguments": {"query": "React internships", "engine": "google"}},
    ]
    for item in os_actions:
        plan = validate_response({"status": "action", **item})
        res = executor.execute(plan)
        assert res.success is True, f"{item['action']} failed: {res.message}"

    assert ("hotkey", ("ctrl", "t")) in input_backend.events
    assert ("hotkey", ("ctrl", "w")) in input_backend.events
    assert ("write", "https://github.com") in input_backend.events
    assert ("write", "https://www.google.com/search?q=React+internships") in input_backend.events

    # open_search_result must fail loudly in normal mode (no silent fallback)
    dom_plan = validate_response({"status": "action", "action": "open_search_result", "arguments": {"index": 1}})
    dom_res = executor.execute(dom_plan)
    assert dom_res.success is False
    assert dom_res.error_type == "UnsupportedCapabilityError"


def test_window_focus_verification_refuses_wrong_foreground_app(tmp_path: Path) -> None:
    executor, controller, input_backend, _, _ = _make_stage4_setup(tmp_path, fg_process="notepad.exe")
    controller.set_active_browser("chrome")

    res = executor.execute(validate_response({"status": "action", "action": "close_tab", "arguments": {}}))
    assert res.success is False
    assert res.error_type == "WindowFocusError"
    assert input_backend.events == []


def test_dedicated_cdp_and_firefox_actions_including_open_search_result(tmp_path: Path) -> None:
    safe_field = {"isEditable": True, "type": "search", "name": "q", "id": "searchbox", "autocomplete": "off"}
    page = _MockPage(field_meta=safe_field, result_count=5)
    executor, _, _, mock_page, mock_ctx = _make_stage4_setup(tmp_path, fg_process="chrome.exe", page=page)

    # Dedicated Chromium (CDP)
    r_launch = executor.execute(
        validate_response({"status": "action", "action": "launch_browser", "arguments": {"browser": "chrome"}}),
        session_mode="dedicated",
    )
    assert r_launch.success is True
    assert r_launch.session_mode == "dedicated"

    for item in [
        {"action": "navigate_to", "arguments": {"url": "https://example.com"}},
        {"action": "search_web", "arguments": {"query": "Python tutorials", "engine": "youtube"}},
        {"action": "open_search_result", "arguments": {"index": 1}},
        {"action": "scroll_page", "arguments": {"direction": "down", "amount": "medium"}},
        {"action": "navigate_back", "arguments": {}},
        {"action": "navigate_forward", "arguments": {}},
        {"action": "refresh_page", "arguments": {}},
        {"action": "type_text", "arguments": {"text": "hello world"}},
        {"action": "new_tab", "arguments": {}},
        {"action": "switch_tab", "arguments": {"direction": "next"}},
        {"action": "close_tab", "arguments": {}},
        {"action": "bookmark_page", "arguments": {}},
    ]:
        res = executor.execute(validate_response({"status": "action", **item}))
        assert res.success is True, f"{item['action']} failed: {res.message}"

    assert mock_page.clicked_results == [0]
    assert ("type", "hello world") in mock_page.calls
    assert mock_ctx.new_pages_created == 1

    # Dedicated Firefox (Playwright-managed)
    r_fx = executor.execute(
        validate_response({"status": "action", "action": "launch_browser", "arguments": {"browser": "firefox"}}),
        session_mode="dedicated",
    )
    assert r_fx.success is True
    r_fx_res = executor.execute(
        validate_response({"status": "action", "action": "open_search_result", "arguments": {"index": 2}})
    )
    assert r_fx_res.success is True
    assert mock_page.clicked_results == [0, 1]


@pytest.mark.parametrize(
    "unsafe_field",
    [
        {"isEditable": False},
        {"isEditable": True, "type": "password", "name": "user_pass"},
        {"isEditable": True, "type": "text", "name": "card_number", "autocomplete": "cc-number"},
        {"isEditable": True, "type": "text", "id": "cvv_input"},
        {"isEditable": True, "type": "text", "placeholder": "Enter OTP code"},
        {"isEditable": True, "type": "text", "id": "f1", "associatedLabels": "Credit Card Number"},
        {"isEditable": True, "type": "text", "name": "q", "readOnly": True},
        {"isEditable": True, "type": "text", "name": "q", "disabled": True},
        {"isEditable": True, "type": "text"},
    ],
)
def test_type_text_rejects_sensitive_or_unidentified_fields(tmp_path: Path, unsafe_field: dict) -> None:
    page = _MockPage(field_meta=unsafe_field)
    executor, _, _, mock_page, _ = _make_stage4_setup(tmp_path, fg_process="chrome.exe", page=page)
    executor.execute(
        validate_response({"status": "action", "action": "launch_browser", "arguments": {"browser": "chrome"}}),
        session_mode="dedicated",
    )

    res = executor.execute(validate_response({"status": "action", "action": "type_text", "arguments": {"text": "secret"}}))
    assert res.success is False
    assert res.error_type == "UnsafeFieldError"
    assert ("type", "secret") not in mock_page.calls


def test_type_text_refused_in_normal_mode_without_dom_verification(tmp_path: Path) -> None:
    executor, controller, input_backend, _, _ = _make_stage4_setup(tmp_path, fg_process="chrome.exe")
    controller.set_active_browser("chrome")

    res = executor.execute(validate_response({"status": "action", "action": "type_text", "arguments": {"text": "hello"}}))
    assert res.success is False
    assert res.error_type == "UnsafeFieldError"
    assert input_backend.events == []


def test_action_executor_stop_cancellation_mechanism(tmp_path: Path) -> None:
    executor, controller, input_backend, _, _ = _make_stage4_setup(tmp_path, fg_process="chrome.exe")
    controller.set_active_browser("chrome")

    executor.request_stop()
    assert executor.is_stopped is True
    cancelled = executor.execute(validate_response({"status": "action", "action": "refresh_page", "arguments": {}}))
    assert cancelled.success is False
    assert cancelled.status == "cancelled"
    assert cancelled.error_type == "ActionCancelledError"
    assert input_backend.events == []

    executor.reset_stop()
    resumed = executor.execute(validate_response({"status": "action", "action": "refresh_page", "arguments": {}}))
    assert resumed.success is True


def test_mid_execution_stop_interrupts_navigate_and_reports_cancelled(tmp_path: Path) -> None:
    executor, controller, input_backend, _, _ = _make_stage4_setup(tmp_path, fg_process="chrome.exe")
    controller.set_active_browser("chrome")

    original_hotkey = input_backend.hotkey

    def stop_after_hotkey(*keys: str) -> None:
        original_hotkey(*keys)
        executor.request_stop()

    input_backend.hotkey = stop_after_hotkey

    res = executor.execute(validate_response({"status": "action", "action": "navigate_to", "arguments": {"url": "https://example.com"}}))
    assert res.success is False
    assert res.status == "cancelled"
    assert res.error_type == "ActionCancelledError"
    assert ("hotkey", ("ctrl", "l")) in input_backend.events
    assert not any(ev[0] == "write" for ev in input_backend.events)


def test_dedicated_bookmark_requires_foreground_browser_focus(tmp_path: Path) -> None:
    executor, _, input_backend, _, _ = _make_stage4_setup(tmp_path, fg_process="notepad.exe")
    executor.execute(
        validate_response({"status": "action", "action": "launch_browser", "arguments": {"browser": "chrome"}}),
        session_mode="dedicated",
    )

    res = executor.execute(validate_response({"status": "action", "action": "bookmark_page", "arguments": {}}))
    assert res.success is False
    assert res.error_type == "WindowFocusError"
    assert input_backend.events == []
