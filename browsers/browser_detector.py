"""Detects installed Windows browsers via Registry and standard installation paths."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
from typing import Callable, Literal
import winreg

BrowserName = Literal["brave", "chrome", "edge", "firefox"]
EngineFamily = Literal["chromium", "firefox"]


@dataclass(frozen=True)
class BrowserSpec:
    """Static metadata and Windows lookup locations for a supported browser."""

    name: BrowserName
    display_name: str
    engine_family: EngineFamily
    executable_name: str
    default_cdp_port: int | None
    standard_paths: tuple[str, ...]


@dataclass(frozen=True)
class BrowserInfo:
    """Detection result for a single browser on the host system."""

    name: BrowserName
    display_name: str
    engine_family: EngineFamily
    installed: bool
    executable_path: Path | None
    detection_source: str | None = None
    error: str | None = None


BROWSER_SPECS: dict[BrowserName, BrowserSpec] = {
    "brave": BrowserSpec(
        name="brave",
        display_name="Brave",
        engine_family="chromium",
        executable_name="brave.exe",
        default_cdp_port=9224,
        standard_paths=(
            r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"%ProgramFiles(x86)%\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"%LocalAppData%\BraveSoftware\Brave-Browser\Application\brave.exe",
        ),
    ),
    "chrome": BrowserSpec(
        name="chrome",
        display_name="Google Chrome",
        engine_family="chromium",
        executable_name="chrome.exe",
        default_cdp_port=9222,
        standard_paths=(
            r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
            r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
            r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
        ),
    ),
    "edge": BrowserSpec(
        name="edge",
        display_name="Microsoft Edge",
        engine_family="chromium",
        executable_name="msedge.exe",
        default_cdp_port=9223,
        standard_paths=(
            r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
            r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe",
        ),
    ),
    "firefox": BrowserSpec(
        name="firefox",
        display_name="Mozilla Firefox",
        engine_family="firefox",
        executable_name="firefox.exe",
        default_cdp_port=None,
        standard_paths=(
            r"%ProgramFiles%\Mozilla Firefox\firefox.exe",
            r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe",
            r"%LocalAppData%\Mozilla Firefox\firefox.exe",
        ),
    ),
}


def _default_registry_reader(executable_name: str) -> list[tuple[str, str]]:
    """Read candidate executable paths from HKLM and HKCU App Paths."""
    candidates: list[tuple[str, str]] = []
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{executable_name}"
    hives = (
        ("HKLM", winreg.HKEY_LOCAL_MACHINE),
        ("HKCU", winreg.HKEY_CURRENT_USER),
    )
    for hive_name, hive in hives:
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, "")
                if isinstance(value, str) and value.strip():
                    candidates.append((f"registry:{hive_name}", value.strip().strip('"')))
        except OSError:
            continue
    return candidates


def _default_is_valid_exe(path: Path) -> bool:
    """Return True if path points to an existing executable file."""
    return path.is_file()


class BrowserDetector:
    """Detects Brave, Chrome, Edge, and Firefox installations on Windows."""

    def __init__(
        self,
        registry_reader: Callable[[str], list[tuple[str, str]]] | None = None,
        is_valid_exe: Callable[[Path], bool] | None = None,
        which_fn: Callable[[str], str | None] | None = None,
        environ: dict[str, str] | None = None,
    ) -> None:
        self._registry_reader = registry_reader or _default_registry_reader
        self._is_valid_exe = is_valid_exe or _default_is_valid_exe
        self._which = which_fn or shutil.which
        self._environ = environ if environ is not None else dict(os.environ)

    def _expand_path(self, raw_path: str) -> Path:
        """Expand Windows environment variables in a candidate path."""
        expanded = raw_path
        for key, value in self._environ.items():
            expanded = expanded.replace(f"%{key}%", value)
        return Path(os.path.expandvars(expanded))

    def detect_browser(self, name: str) -> BrowserInfo:
        """Detect a single supported browser by canonical name."""
        key = name.strip().lower()
        if key not in BROWSER_SPECS:
            raise ValueError(f"Unsupported browser: {name!r}")

        spec = BROWSER_SPECS[key]  # type: ignore[index]
        invalid_candidates: list[str] = []

        # 1. Windows Registry App Paths
        for source, raw_path in self._registry_reader(spec.executable_name):
            candidate = self._expand_path(raw_path)
            if self._is_valid_exe(candidate):
                return BrowserInfo(
                    name=spec.name,
                    display_name=spec.display_name,
                    engine_family=spec.engine_family,
                    installed=True,
                    executable_path=candidate,
                    detection_source=source,
                )
            invalid_candidates.append(f"{source}={candidate}")

        # 2. Standard Windows installation directories
        for raw_path in spec.standard_paths:
            candidate = self._expand_path(raw_path)
            if self._is_valid_exe(candidate):
                return BrowserInfo(
                    name=spec.name,
                    display_name=spec.display_name,
                    engine_family=spec.engine_family,
                    installed=True,
                    executable_path=candidate,
                    detection_source="standard_path",
                )

        # 3. PATH lookup fallback
        which_hit = self._which(spec.executable_name)
        if which_hit:
            candidate = Path(which_hit)
            if self._is_valid_exe(candidate):
                return BrowserInfo(
                    name=spec.name,
                    display_name=spec.display_name,
                    engine_family=spec.engine_family,
                    installed=True,
                    executable_path=candidate,
                    detection_source="path",
                )
            invalid_candidates.append(f"path={candidate}")

        error_msg = (
            f"{spec.display_name} executable was not found at registered or standard paths."
        )
        if invalid_candidates:
            error_msg = (
                f"{spec.display_name} not found; invalid candidate(s): "
                + ", ".join(invalid_candidates)
            )

        return BrowserInfo(
            name=spec.name,
            display_name=spec.display_name,
            engine_family=spec.engine_family,
            installed=False,
            executable_path=None,
            detection_source=None,
            error=error_msg,
        )

    def detect_all(self) -> dict[BrowserName, BrowserInfo]:
        """Detect all four supported browsers."""
        return {name: self.detect_browser(name) for name in BROWSER_SPECS}

    def get_installed_browsers(self) -> tuple[BrowserName, ...]:
        """Return canonical names of all installed supported browsers."""
        return tuple(name for name, info in self.detect_all().items() if info.installed)
