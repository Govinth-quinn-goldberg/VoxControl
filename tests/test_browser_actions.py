"""Tests for Windows desktop browser detection, profile mapping, launching, and actions."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from ai.response_validator import validate_response
from browsers.browser_actions import (
    BrowserActionCancelledError,
    BrowserActionError,
    BrowserActions,
    build_search_url,
)
from browsers.webpage_inspector import (
    AmbiguousElementError,
    ElementNotFoundError,
    SensitiveElementError,
    WebpageElement,
    WebpageInspectionError,
    WebpageInspector,
    resolve_unique_element,
    select_search_result_link,
)
from browsers.browser_controller import BrowserController
from browsers.browser_detector import BROWSER_SPECS, BrowserDetector, BrowserInfo
from browsers.browser_launcher import (
    BrowserLaunchError,
    BrowserLauncher,
    BrowserNotInstalledError,
    InvalidBrowserExecutableError,
    ProfileLockedError,
    UnsupportedBrowserError,
)
from browsers.windows_automation import (
    ForegroundVerificationError,
    WindowActivationError,
    WindowInfo,
    WindowNotFoundError,
)
from core.action_executor import ActionExecutor
from core.command_mapper import CommandMapper, CommandMappingError


def _create_fake_exe(tmp_path: Path, rel_path: str) -> Path:
    exe = tmp_path / rel_path
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text("fake-exe", encoding="utf-8")
    return exe


def _fake_window(hwnd: int = 101, pid: int = 4321, exe: str = "chrome.exe", title: str = "New Tab") -> WindowInfo:
    return WindowInfo(hwnd=hwnd, pid=pid, executable_name=exe, title=title, is_minimized=False)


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
    assert results["brave"].installed is True and results["brave"].executable_path == brave_exe
    assert results["chrome"].installed is True and results["chrome"].executable_path == chrome_exe
    assert results["edge"].installed is True and results["edge"].executable_path == edge_exe
    assert results["firefox"].installed is True and results["firefox"].executable_path == firefox_exe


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
    assert brave.error is not None and "invalid candidate" in brave.error.lower()

    launcher = BrowserLauncher(detector=detector, profile_root=tmp_path / "profiles")
    with pytest.raises(BrowserNotInstalledError):
        launcher.launch("brave")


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
        launcher.launch("chrome")


def test_active_browser_resolution_does_not_default_to_chrome(tmp_path: Path) -> None:
    edge_exe = _create_fake_exe(tmp_path, "msedge.exe")
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(edge_exe))] if exe == "msedge.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    win = _fake_window(hwnd=202, pid=4321, exe="msedge.exe", title="Microsoft Edge")
    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=4321, poll=lambda: None),
        find_windows_fn=lambda exe, preferred_pid=None: [],
        wait_window_fn=lambda exe, **kw: win,
        activate_window_fn=lambda hwnd, exe: win,
    )

    with pytest.raises(UnsupportedBrowserError):
        launcher.launch("active", active_browser=None)

    res = launcher.launch("active", active_browser="edge")
    assert res.browser == "edge"
    assert res.hwnd == 202
    assert res.pid == 4321


@pytest.mark.parametrize("browser_name", ["brave", "chrome", "edge", "firefox"])
def test_launch_all_four_browsers_isolated_without_cdp(tmp_path: Path, browser_name: str) -> None:
    exe_name = BROWSER_SPECS[browser_name].executable_name  # type: ignore[index]
    fake_exe = _create_fake_exe(tmp_path, exe_name)
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(fake_exe))] if exe == exe_name else [],
        which_fn=lambda _: None,
        environ={},
    )
    launched_cmds: list[list[str]] = []
    win = _fake_window(hwnd=555, pid=9001, exe=exe_name, title=f"{browser_name} window")

    def fake_popen(cmd: list[str]):
        launched_cmds.append(cmd)
        return SimpleNamespace(pid=9001, poll=lambda: None)

    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=fake_popen,
        find_windows_fn=lambda exe, preferred_pid=None: [],
        wait_window_fn=lambda exe, **kw: win,
        activate_window_fn=lambda hwnd, exe: win,
    )
    res = launcher.launch(browser_name)
    assert res.browser == browser_name
    assert res.cdp_port is None
    assert res.hwnd == 555
    assert len(launched_cmds) == 1
    if browser_name == "firefox":
        assert "-no-remote" in launched_cmds[0]
        assert "-profile" in launched_cmds[0]
    else:
        assert any(arg.startswith("--user-data-dir=") for arg in launched_cmds[0])


def test_existing_window_activated_without_duplicate_launch(tmp_path: Path) -> None:
    brave_exe = _create_fake_exe(tmp_path, "brave.exe")
    local_app = tmp_path / "LocalAppData"
    user_data = local_app / "BraveSoftware" / "Brave-Browser" / "User Data"
    (user_data / "Default").mkdir(parents=True)
    (user_data / "Local State").write_text(
        '{"profile": {"info_cache": {"Default": {"name": "Personal"}}}}',
        encoding="utf-8",
    )

    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(brave_exe))] if exe == "brave.exe" else [],
        which_fn=lambda _: None,
        environ={"LocalAppData": str(local_app), "AppData": str(tmp_path / "AppData")},
    )
    popen_calls: list[list[str]] = []
    win = _fake_window(hwnd=777, pid=8888, exe="brave.exe", title="Brave")

    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: popen_calls.append(cmd) or SimpleNamespace(pid=1234, poll=lambda: None),
        find_windows_fn=lambda exe, preferred_pid=None: [win] if exe == "brave.exe" else [],
        activate_window_fn=lambda hwnd, exe: win,
    )
    profiles = detector.list_profiles("brave", voxcontrol_profile_root=tmp_path / "profiles")
    existing = [p for p in profiles if p.profile_type == "existing"][0]

    res = launcher.launch("brave", profile=existing)
    assert res.hwnd == 777
    assert popen_calls == []
    assert "Activated existing Brave" in res.message


def test_launch_errors_for_immediate_exit_missing_window_and_activation_failure(tmp_path: Path) -> None:
    chrome_exe = _create_fake_exe(tmp_path, "chrome.exe")
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(chrome_exe))] if exe == "chrome.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )

    # 1. Immediate non-zero exit
    l1 = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=1, poll=lambda: 1),
        find_windows_fn=lambda exe, preferred_pid=None: [],
    )
    with pytest.raises(BrowserLaunchError, match="exited immediately"):
        l1.launch("chrome")

    # 2. Window not found
    l2 = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=1, poll=lambda: None),
        find_windows_fn=lambda exe, preferred_pid=None: [],
        wait_window_fn=lambda exe, **kw: (_ for _ in ()).throw(WindowNotFoundError("no window")),
    )
    with pytest.raises(BrowserLaunchError, match="no window"):
        l2.launch("chrome")

    # 3. Activation failure
    l3 = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=1, poll=lambda: None),
        find_windows_fn=lambda exe, preferred_pid=None: [],
        wait_window_fn=lambda exe, **kw: _fake_window(exe="chrome.exe"),
        activate_window_fn=lambda hwnd, exe: (_ for _ in ()).throw(WindowActivationError("blocked")),
    )
    with pytest.raises(BrowserLaunchError, match="blocked"):
        l3.launch("chrome")


def test_host_detection_runs_without_assuming_brave_is_installed() -> None:
    detector = BrowserDetector()
    all_browsers = detector.detect_all()
    assert set(all_browsers.keys()) == {"brave", "chrome", "edge", "firefox"}


def test_existing_chromium_and_firefox_profile_discovery_and_locks(tmp_path: Path) -> None:
    local_app = tmp_path / "LocalAppData"
    app_data = tmp_path / "AppData"
    chrome_ud = local_app / "Google" / "Chrome" / "User Data"
    (chrome_ud / "Default").mkdir(parents=True)
    (chrome_ud / "Profile 1").mkdir(parents=True)
    (chrome_ud / "Local State").write_text(
        '{"profile": {"info_cache": {"Default": {"name": "Work"}, "Profile 1": {"name": "Personal"}}}}',
        encoding="utf-8",
    )

    ff_root = app_data / "Mozilla" / "Firefox"
    ff_p1 = ff_root / "Profiles" / "abc.default-release"
    ff_p1.mkdir(parents=True)
    (ff_p1 / "parent.lock").write_text("locked", encoding="utf-8")
    (ff_root / "profiles.ini").write_text(
        "[Profile0]\nName=default-release\nIsRelative=1\nPath=Profiles/abc.default-release\nDefault=1\n",
        encoding="utf-8",
    )

    detector = BrowserDetector(
        registry_reader=lambda exe: [],
        which_fn=lambda _: None,
        environ={"LocalAppData": str(local_app), "AppData": str(app_data)},
    )
    chrome_profiles = detector.list_profiles("chrome", voxcontrol_profile_root=tmp_path / "vc")
    assert [p.profile_name for p in chrome_profiles[:2]] == ["Work", "Personal"]
    assert detector.resolve_profile(chrome_profiles, "2") == chrome_profiles[1]
    assert detector.resolve_profile(chrome_profiles, "#1") == chrome_profiles[0]
    assert detector.resolve_profile(chrome_profiles, "#1 Work") == chrome_profiles[0]
    assert detector.resolve_profile(chrome_profiles, "<#1 Work>") == chrome_profiles[0]
    assert detector.resolve_profile(chrome_profiles, "Profile 1") == chrome_profiles[1]
    assert detector.resolve_profile(chrome_profiles, "profile 1") == chrome_profiles[1]
    # Mismatched number + name must NOT resolve
    assert detector.resolve_profile(chrome_profiles, "#2 Work") is None

    # Unknown profile error must list available profiles and never fall back
    chrome_exe = _create_fake_exe(tmp_path, "chrome.exe")
    chrome_det = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(chrome_exe))] if exe == "chrome.exe" else [],
        which_fn=lambda _: None,
        environ={"LocalAppData": str(local_app), "AppData": str(app_data)},
    )
    ctrl = BrowserController(launcher=BrowserLauncher(detector=chrome_det, profile_root=tmp_path / "vc"))
    mapper = CommandMapper()
    with pytest.raises(BrowserActionError, match="Available profiles:.*Work"):
        ctrl.execute_command(
            mapper.map_action(
                validate_response({"status": "action", "action": "launch_browser", "arguments": {"browser": "chrome", "profile": "nonexistent_xyz"}})
            )
        )

    ff_exe = _create_fake_exe(tmp_path, "firefox.exe")
    ff_detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(ff_exe))] if exe == "firefox.exe" else [],
        which_fn=lambda _: None,
        environ={"LocalAppData": str(local_app), "AppData": str(app_data)},
    )
    ff_profiles = ff_detector.list_profiles("firefox", voxcontrol_profile_root=tmp_path / "vc")
    ff_existing = [p for p in ff_profiles if p.profile_type == "existing"][0]

    launcher = BrowserLauncher(
        detector=ff_detector,
        profile_root=tmp_path / "vc",
        find_windows_fn=lambda exe, preferred_pid=None: [],
    )
    with pytest.raises(ProfileLockedError, match="parent.lock"):
        launcher.launch("firefox", profile=ff_existing)


def test_command_mapper_rejects_raw_llm_output_and_invalid_arguments() -> None:
    mapper = CommandMapper()
    with pytest.raises(CommandMappingError):
        mapper.map_action('{"status": "action", "action": "launch_browser"}')

    with pytest.raises(CommandMappingError):
        mapper.map_action({"status": "action", "action": "search_web", "arguments": {"query": "test"}})

    clarify = validate_response({"status": "clarify", "question": "Which tab?"})
    assert isinstance(clarify, object)
    with pytest.raises(CommandMappingError):
        mapper.map_action(clarify)


def test_desktop_search_navigation_and_shortcut_actions(tmp_path: Path) -> None:
    chrome_exe = _create_fake_exe(tmp_path, "chrome.exe")
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(chrome_exe))] if exe == "chrome.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    win = _fake_window(hwnd=333, pid=2222, exe="chrome.exe", title="Google Chrome")
    events: list[tuple] = []

    actions = BrowserActions(
        find_windows_fn=lambda exe, preferred_pid=None: [win],
        activate_window_fn=lambda hwnd, exe: win,
        verify_foreground_fn=lambda exe: win,
        enter_url_fn=lambda url, exe: events.append(("enter_url", url, exe)) or win,
        send_hotkey_fn=lambda exe, *keys: events.append(("hotkey", exe, keys)) or win,
        press_key_fn=lambda exe, key: events.append(("press", exe, key)) or win,
        type_text_fn=lambda exe, text: events.append(("type", exe, text)) or win,
        scroll_fn=lambda exe, clicks: events.append(("scroll", exe, clicks)) or win,
    )
    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=2222, poll=lambda: None),
        find_windows_fn=lambda exe, preferred_pid=None: [],
        wait_window_fn=lambda exe, **kw: win,
        activate_window_fn=lambda hwnd, exe: win,
    )
    controller = BrowserController(launcher=launcher, actions=actions)
    mapper = CommandMapper()

    def run(payload: dict):
        plan = validate_response({"status": "action", **payload})
        return controller.execute_command(mapper.map_action(plan))

    assert run({"action": "launch_browser", "arguments": {"browser": "chrome"}}).success is True
    assert run({"action": "activate_browser", "arguments": {"browser": "chrome"}}).success is True
    assert run({"action": "search_web", "arguments": {"query": "recent anime 2026", "engine": "google"}}).success is True
    assert run({"action": "navigate_to", "arguments": {"url": "github.com"}}).success is True
    assert run({"action": "go_back", "arguments": {}}).success is True
    assert run({"action": "go_forward", "arguments": {}}).success is True
    assert run({"action": "refresh_page", "arguments": {}}).success is True
    assert run({"action": "new_tab", "arguments": {}}).success is True
    assert run({"action": "close_tab", "arguments": {}}).success is True
    assert run({"action": "switch_tab", "arguments": {"direction": "next"}}).success is True
    assert run({"action": "scroll_page", "arguments": {"direction": "down", "amount": "medium"}}).success is True
    assert run({"action": "press_key", "arguments": {"key": "ENTER"}}).success is True
    assert run({"action": "type_text", "arguments": {"text": "hello"}}).success is True
    assert run({"action": "bookmark_page", "arguments": {}}).success is True

    assert ("enter_url", build_search_url("recent anime 2026", "google"), "chrome.exe") in events
    assert ("enter_url", "https://github.com", "chrome.exe") in events
    assert ("hotkey", "chrome.exe", ("ctrl", "t")) in events
    assert ("hotkey", "chrome.exe", ("ctrl", "w")) in events
    assert ("press", "chrome.exe", "f5") in events
    assert ("scroll", "chrome.exe", -540) in events


def test_webpage_element_identification_interaction_and_ambiguity(tmp_path: Path) -> None:
    amazon_search = WebpageElement(
        element_id="el_1",
        element_type="search_input",
        role="Edit",
        name="Search Amazon.in",
        placeholder="Search Amazon.in",
        label="Search Amazon.in",
        visible_text="Search Amazon.in",
        automation_id="twotabsearchtextbox",
        is_visible=True,
        is_enabled=True,
        is_interactable=True,
        bounds=(200, 100, 600, 140),
    )
    login_btn = WebpageElement(
        element_id="el_2",
        element_type="button",
        role="Button",
        name="Login",
        placeholder="",
        label="Login",
        visible_text="Login",
        automation_id="login-btn",
        is_visible=True,
        is_enabled=True,
        is_interactable=True,
        bounds=(700, 100, 780, 140),
    )
    cart_link = WebpageElement(
        element_id="el_3",
        element_type="link",
        role="Hyperlink",
        name="Add to Cart",
        placeholder="",
        label="Add to Cart",
        visible_text="Add to Cart",
        automation_id="add-cart",
        is_visible=True,
        is_enabled=True,
        is_interactable=True,
        bounds=(700, 200, 820, 230),
    )
    pwd_input = WebpageElement(
        element_id="el_4",
        element_type="text_input",
        role="Edit",
        name="Password",
        placeholder="Enter password",
        label="Password",
        visible_text="",
        automation_id="ap_password",
        is_visible=True,
        is_enabled=True,
        is_interactable=True,
        is_password=True,
        bounds=(200, 300, 400, 340),
    )
    elements = [amazon_search, login_btn, cart_link, pwd_input]

    # Ambiguity check
    dup_btns = [
        login_btn,
        WebpageElement("el_9", "button", "Button", "Login", "", "Login", "Login", "login-2", True, True, True),
    ]
    with pytest.raises(AmbiguousElementError):
        resolve_unique_element(dup_btns, "Login", "button")
    with pytest.raises(ElementNotFoundError):
        resolve_unique_element(elements, "NonExistentButton", "button")

    chrome_exe = _create_fake_exe(tmp_path, "chrome.exe")
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(chrome_exe))] if exe == "chrome.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    win = _fake_window(hwnd=333, pid=2222, exe="chrome.exe", title="Amazon.in - Google Chrome")
    ops: list[tuple] = []

    class _FakeInspector(WebpageInspector):
        def inspect_hwnd(self, hwnd: int, max_elements: int = 80) -> list[WebpageElement]:
            return elements

        def click_element(self, el: WebpageElement, expected_exe: str) -> str:
            ops.append(("click", el.automation_id, expected_exe))
            return f"Clicked {el.element_type} '{el.name}'."

        def fill_element(self, el: WebpageElement, text: str, expected_exe: str, clear_first: bool = True, submit: bool = False) -> str:
            if el.is_password:
                raise SensitiveElementError("Refused password field")
            ops.append(("fill", el.automation_id, text, submit, expected_exe))
            return f"Entered '{text}' into '{el.name}'."

    actions = BrowserActions(
        find_windows_fn=lambda exe, preferred_pid=None: [win],
        activate_window_fn=lambda hwnd, exe: win,
        verify_foreground_fn=lambda exe: win,
        send_hotkey_fn=lambda exe, *keys: ops.append(("hotkey", exe, keys)) or win,
        inspector=_FakeInspector(),
    )
    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=2222, poll=lambda: None),
        find_windows_fn=lambda exe, preferred_pid=None: [],
        wait_window_fn=lambda exe, **kw: win,
        activate_window_fn=lambda hwnd, exe: win,
    )
    controller = BrowserController(launcher=launcher, actions=actions)
    mapper = CommandMapper()

    def run(payload: dict):
        return controller.execute_command(mapper.map_action(validate_response({"status": "action", **payload})))

    assert run({"action": "launch_browser", "arguments": {"browser": "chrome"}}).success is True
    assert "twotabsearchtextbox" in run({"action": "inspect_page", "arguments": {}}).message
    assert run({"action": "click_element", "arguments": {"text": "search bar", "element_type": "input"}}).success is True
    assert run({"action": "fill_input", "arguments": {"target": "search bar", "text": "Dune poster", "submit": True}}).success is True
    assert run({"action": "click_element", "arguments": {"text": "Login", "element_type": "button"}}).success is True
    assert run({"action": "click_element", "arguments": {"text": "Add to Cart", "element_type": "link"}}).success is True
    # Distinguish browser address bar from webpage search input
    assert run({"action": "find_and_focus_input", "arguments": {"purpose": "address_bar"}}).success is True

    assert ("click", "twotabsearchtextbox", "chrome.exe") in ops
    assert ("fill", "twotabsearchtextbox", "Dune poster", True, "chrome.exe") in ops
    assert ("click", "login-btn", "chrome.exe") in ops
    assert ("click", "add-cart", "chrome.exe") in ops
    assert ("hotkey", "chrome.exe", ("ctrl", "l")) in ops

    # Password field must be rejected
    with pytest.raises(BrowserActionError, match="password"):
        run({"action": "fill_input", "arguments": {"target": "Password", "text": "secret123"}})

    # Missing element must fail explicitly
    with pytest.raises(BrowserActionError, match="No webpage element"):
        run({"action": "click_element", "arguments": {"text": "Does Not Exist"}})


def test_wrong_foreground_window_refuses_keystrokes(tmp_path: Path) -> None:
    brave_exe = _create_fake_exe(tmp_path, "brave.exe")
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(brave_exe))] if exe == "brave.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    brave_win = _fake_window(hwnd=10, pid=100, exe="brave.exe", title="Brave")
    keystrokes_sent: list[str] = []

    actions = BrowserActions(
        find_windows_fn=lambda exe, preferred_pid=None: [brave_win],
        activate_window_fn=lambda hwnd, exe: (_ for _ in ()).throw(
            ForegroundVerificationError("Expected brave.exe in foreground, but found notepad.exe.")
        ),
        enter_url_fn=lambda url, exe: keystrokes_sent.append(url) or brave_win,
    )
    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=100, poll=lambda: None),
        find_windows_fn=lambda exe, preferred_pid=None: [],
        wait_window_fn=lambda exe, **kw: brave_win,
        activate_window_fn=lambda hwnd, exe: brave_win,
    )
    controller = BrowserController(launcher=launcher, actions=actions)
    mapper = CommandMapper()

    controller.execute_command(
        mapper.map_action(validate_response({"status": "action", "action": "launch_browser", "arguments": {"browser": "brave"}}))
    )
    with pytest.raises(BrowserActionError, match="notepad.exe"):
        controller.execute_command(
            mapper.map_action(validate_response({"status": "action", "action": "search_web", "arguments": {"query": "test"}}))
        )
    assert keystrokes_sent == []


def test_action_executor_stop_cancellation(tmp_path: Path) -> None:
    edge_exe = _create_fake_exe(tmp_path, "msedge.exe")
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(edge_exe))] if exe == "msedge.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    win = _fake_window(hwnd=44, pid=444, exe="msedge.exe", title="Edge")
    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=444, poll=lambda: None),
        find_windows_fn=lambda exe, preferred_pid=None: [],
        wait_window_fn=lambda exe, **kw: win,
        activate_window_fn=lambda hwnd, exe: win,
    )
    controller = BrowserController(launcher=launcher, actions=BrowserActions())
    executor = ActionExecutor(controller=controller)
    executor.request_stop()
    plan = validate_response({"status": "action", "action": "launch_browser", "arguments": {"browser": "edge"}})
    res = executor.execute(plan)
    assert res.success is False
    assert res.status == "cancelled"


def test_delayed_render_page_readiness_diagnostics_and_youtube_video_result() -> None:
    youtube_search = WebpageElement(
        element_id="el_yt",
        element_type="search_input",
        role="ComboBox",
        name="Search",
        placeholder="Search",
        label="Search",
        visible_text="Search",
        automation_id="",
        is_visible=True,
        is_enabled=True,
        is_interactable=True,
        bounds=(400, 150, 900, 195),
    )
    amazon_dropdown = WebpageElement(
        element_id="el_dd",
        element_type="dropdown",
        role="ComboBox",
        name="Search in",
        placeholder="",
        label="Search in",
        visible_text="All",
        automation_id="searchDropdownBox",
        is_visible=True,
        is_enabled=True,
        is_interactable=True,
        bounds=(300, 150, 390, 195),
    )
    amazon_search = WebpageElement(
        element_id="el_amz",
        element_type="search_input",
        role="Edit",
        name="Search Amazon",
        placeholder="Search Amazon",
        label="Search Amazon",
        visible_text="",
        automation_id="twotabsearchtextbox",
        is_visible=True,
        is_enabled=True,
        is_interactable=True,
        bounds=(400, 150, 900, 195),
    )
    unrelated_email = WebpageElement(
        element_id="el_em",
        element_type="text_input",
        role="Edit",
        name="Email or mobile phone number",
        placeholder="",
        label="Email",
        visible_text="",
        automation_id="ap_email",
        is_visible=True,
        is_enabled=True,
        is_interactable=True,
        bounds=(400, 300, 700, 340),
    )

    # 1. Natural-language "search bar" matches YouTube "Search" and Amazon "Search Amazon" (never dropdown/email)
    assert resolve_unique_element([youtube_search, unrelated_email], "search bar", "input") == youtube_search
    assert resolve_unique_element([amazon_dropdown, amazon_search, unrelated_email], "search bar", "input") == amazon_search

    # 2. Delayed render & transient UIA errors before search field appears
    class _DelayedInspector(WebpageInspector):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def inspect_hwnd(self, hwnd: int, max_elements: int = 120) -> list[WebpageElement]:
            self.calls += 1
            self._last_doc_found = self.calls >= 2
            if self.calls == 1:
                raise RuntimeError("Transient UIA COM busy")
            if self.calls == 2:
                return []  # Document found, elements not yet rendered
            return [youtube_search]

    delayed = _DelayedInspector()
    report = delayed.wait_for_page_ready(hwnd=1, timeout=1.0, poll_interval=0.01)
    assert report.ready is True
    assert report.refreshes >= 3

    delayed2 = _DelayedInspector()
    found_el = delayed2.wait_and_resolve(hwnd=1, query="search bar", element_type="input", timeout=1.0, poll_interval=0.01)
    assert found_el == youtube_search
    assert delayed2.calls >= 3

    # 3. Missing element timeout includes full diagnostics
    class _EmptyInspector(WebpageInspector):
        def inspect_hwnd(self, hwnd: int, max_elements: int = 120) -> list[WebpageElement]:
            self._last_doc_found = True
            return [unrelated_email]

    empty_insp = _EmptyInspector()
    with pytest.raises(ElementNotFoundError) as exc_info:
        empty_insp.wait_and_resolve(
            hwnd=1,
            query="search bar",
            element_type="input",
            timeout=0.05,
            poll_interval=0.01,
            browser_name="Google Chrome",
        )
    msg = str(exc_info.value)
    assert "browser=Google Chrome" in msg
    assert "document_ready=True" in msg
    assert "uia_refreshes=" in msg
    assert "Email or mobile phone number" in msg

    # 4. Cancellation while waiting
    with pytest.raises(WebpageInspectionError, match="Cancelled"):
        empty_insp.wait_and_resolve(hwnd=1, query="search bar", timeout=2.0, cancel_check=lambda: True)
    with pytest.raises(WebpageInspectionError, match="Cancelled"):
        empty_insp.wait_for_page_ready(hwnd=1, timeout=2.0, cancel_check=lambda: True)

    # 5. YouTube video result selection skips logo/nav/ads and picks first actual video-title
    yt_results = [
        WebpageElement("el_1", "link", "Hyperlink", "YouTube Home", "", "", "YouTube Home", "logo", True, True, True),
        WebpageElement("el_2", "link", "Hyperlink", "Shorts", "", "", "Shorts", "endpoint", True, True, True),
        WebpageElement("el_3", "link", "Hyperlink", "Sign in", "", "", "Sign in", "", True, True, True),
        WebpageElement("el_4", "link", "Hyperlink", "Watch", "", "", "Watch", "", True, True, True),
        WebpageElement("el_5", "link", "Hyperlink", "AI Agents Tutorial for Beginners", "", "", "AI Agents Tutorial for Beginners", "video-title", True, True, True),
    ]
    assert select_search_result_link(yt_results, 1).automation_id == "video-title"
