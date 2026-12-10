"""Detects installed Windows browsers via Registry and standard installation paths."""

from __future__ import annotations

import configparser
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
from typing import Callable, Literal
import winreg

BrowserName = Literal["brave", "chrome", "edge", "firefox"]
EngineFamily = Literal["chromium", "firefox"]
ProfileType = Literal["voxcontrol", "existing"]


@dataclass(frozen=True)
class BrowserProfileInfo:
    """Metadata for either a VoxControl-managed or existing user browser profile."""

    browser: BrowserName
    profile_id: str
    display_name: str
    profile_name: str
    profile_type: ProfileType
    profile_dir: Path
    profile_directory: str | None = None
    position: int | None = None
    limitation_note: str | None = None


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
        self._environ = {
            k.upper(): v for k, v in (environ if environ is not None else os.environ).items()
        }

    def _expand_path(self, raw_path: str) -> Path:
        """Expand Windows environment variables case-insensitively."""
        expanded = re.sub(
            r"%([^%]+)%",
            lambda m: self._environ.get(m.group(1).upper(), m.group(0)),
            raw_path,
        )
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

    def _get_existing_user_data_root(self, browser_name: BrowserName) -> Path | None:
        """Return the standard Windows user-data root for existing browser profiles."""
        local_app = self._environ.get("LOCALAPPDATA", "")
        app_data = self._environ.get("APPDATA", "")
        mapping = {
            "chrome": Path(local_app) / "Google" / "Chrome" / "User Data" if local_app else None,
            "edge": Path(local_app) / "Microsoft" / "Edge" / "User Data" if local_app else None,
            "brave": Path(local_app) / "BraveSoftware" / "Brave-Browser" / "User Data" if local_app else None,
            "firefox": Path(app_data) / "Mozilla" / "Firefox" / "Profiles" if app_data else None,
        }
        return mapping.get(browser_name)

    def list_profiles(
        self,
        browser_name: BrowserName,
        voxcontrol_profile_root: Path | None = None,
    ) -> list[BrowserProfileInfo]:
        """List existing user profiles (with real names & positions) and VoxControl profiles."""
        profiles: list[BrowserProfileInfo] = []
        user_root = self._get_existing_user_data_root(browser_name)

        if user_root is not None and user_root.is_dir():
            if browser_name in {"chrome", "edge", "brave"}:
                profiles.extend(self._list_chromium_existing_profiles(browser_name, user_root))
            elif browser_name == "firefox":
                profiles.extend(self._list_firefox_existing_profiles(user_root))

        vc_root = (voxcontrol_profile_root or (Path.cwd() / ".voxcontrol_profiles")) / browser_name
        profiles.append(
            BrowserProfileInfo(
                browser=browser_name,
                profile_id="voxcontrol:default",
                display_name="VoxControl Isolated (default)",
                profile_name="VoxControl Default",
                profile_type="voxcontrol",
                profile_dir=vc_root.resolve(),
            )
        )
        if vc_root.is_dir():
            for entry in sorted(vc_root.iterdir()):
                if entry.is_dir() and entry.name.startswith("custom_"):
                    label = entry.name[len("custom_") :]
                    profiles.append(
                        BrowserProfileInfo(
                            browser=browser_name,
                            profile_id=f"voxcontrol:{entry.name}",
                            display_name=f"VoxControl Isolated ({label})",
                            profile_name=label,
                            profile_type="voxcontrol",
                            profile_dir=entry.resolve(),
                        )
                    )
        return profiles

    @staticmethod
    def _list_chromium_existing_profiles(
        browser_name: BrowserName, user_root: Path
    ) -> list[BrowserProfileInfo]:
        """Read Chromium Local State info_cache to map directories to display names."""
        name_map: dict[str, str] = {}
        local_state = user_root / "Local State"
        if local_state.is_file():
            try:
                data = json.loads(local_state.read_text(encoding="utf-8", errors="ignore"))
                info_cache = data.get("profile", {}).get("info_cache", {})
                if isinstance(info_cache, dict):
                    for dir_name, meta in info_cache.items():
                        if isinstance(meta, dict) and isinstance(meta.get("name"), str):
                            name_map[dir_name] = meta["name"]
            except Exception:
                pass

        found: list[BrowserProfileInfo] = []
        pos = 1
        for entry in sorted(user_root.iterdir()):
            if not entry.is_dir():
                continue
            if entry.name == "Default" or entry.name.startswith("Profile "):
                friendly = name_map.get(entry.name, entry.name)
                found.append(
                    BrowserProfileInfo(
                        browser=browser_name,
                        profile_id=f"existing:{entry.name}",
                        display_name=f"#{pos} {friendly} ({entry.name})",
                        profile_name=friendly,
                        profile_type="existing",
                        profile_dir=user_root.resolve(),
                        profile_directory=entry.name,
                        position=pos,
                    )
                )
                pos += 1
        return found

    @staticmethod
    def _list_firefox_existing_profiles(profiles_dir: Path) -> list[BrowserProfileInfo]:
        """Parse Firefox profiles.ini to map displayed profile names to real directories."""
        firefox_root = profiles_dir.parent
        ini_path = firefox_root / "profiles.ini"
        found: list[BrowserProfileInfo] = []
        seen_paths: set[Path] = set()
        pos = 1

        if ini_path.is_file():
            parser = configparser.ConfigParser()
            try:
                parser.read(ini_path, encoding="utf-8")
                for section in parser.sections():
                    if not section.startswith("Profile"):
                        continue
                    name = parser.get(section, "Name", fallback="").strip()
                    raw_path = parser.get(section, "Path", fallback="").strip()
                    is_rel = parser.get(section, "IsRelative", fallback="1").strip() == "1"
                    if not raw_path:
                        continue
                    resolved = (firefox_root / raw_path).resolve() if is_rel else Path(raw_path).resolve()
                    if not resolved.is_dir():
                        continue
                    seen_paths.add(resolved)
                    label = name or resolved.name
                    found.append(
                        BrowserProfileInfo(
                            browser="firefox",
                            profile_id=f"existing:{resolved.name}",
                            display_name=f"#{pos} {label} ({resolved.name})",
                            profile_name=label,
                            profile_type="existing",
                            profile_dir=resolved,
                            position=pos,
                        )
                    )
                    pos += 1
            except Exception:
                pass

        for entry in sorted(profiles_dir.iterdir()):
            resolved = entry.resolve()
            if entry.is_dir() and resolved not in seen_paths:
                found.append(
                    BrowserProfileInfo(
                        browser="firefox",
                        profile_id=f"existing:{entry.name}",
                        display_name=f"#{pos} {entry.name}",
                        profile_name=entry.name,
                        profile_type="existing",
                        profile_dir=resolved,
                        position=pos,
                    )
                )
                pos += 1
        return found

    @staticmethod
    def resolve_profile(
        profiles: list[BrowserProfileInfo],
        selector: str,
    ) -> BrowserProfileInfo | None:
        """Match a profile by display name, profile name, directory, ID, or 1-based position.

        Normalizes formatting characters such as `<`, `>`, quotes, and leading `#`.
        When both a position number and a name are provided (e.g. `#1 undercover`),
        both must refer to the same discovered profile.
        """
        cleaned = selector.strip().strip("<>\"'").strip()
        if not cleaned:
            return None
        lowered = re.sub(r"\s+", " ", cleaned.lower())
        pos_candidate = lowered.lstrip("#").strip()

        # 1. Exact matches (ID, display name, profile name, or directory name)
        for p in profiles:
            if p.profile_id.lower() == lowered or p.display_name.lower() == lowered:
                return p
            if p.profile_name.lower() == lowered:
                return p
            if p.profile_directory and p.profile_directory.lower() == lowered:
                return p

        # 2. Pure position match: "#1" or "1"
        if pos_candidate.isdigit():
            pos_num = int(pos_candidate)
            for p in profiles:
                if p.position is not None and p.position == pos_num:
                    return p
            return None

        # 3. Combined number + name (e.g. "#1 undercover", "1 undercover", "#1 undercover (Default)")
        combo = re.match(r"^#?(\d+)\s+(.+)$", lowered)
        if combo:
            pos_num = int(combo.group(1))
            name_part = combo.group(2).strip()
            # Strip optional trailing "(Default)" / "(Profile N)" if user omitted or kept it
            name_base = re.sub(r"\s*\([^)]*\)\s*$", "", name_part).strip()
            for p in profiles:
                if p.position != pos_num:
                    continue
                if p.profile_name.lower() in {name_part, name_base}:
                    return p
                if p.profile_directory and p.profile_directory.lower() in {name_part, name_base}:
                    return p
                if p.display_name.lower().startswith(f"#{pos_num} {name_base}"):
                    return p
            return None

        return None
