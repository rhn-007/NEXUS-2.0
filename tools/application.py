"""
NEXUS Application Control Tool

Discovers installed Windows applications and launches them by display name.
"""

import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

from tools.base import BaseTool
from tools.response import ToolResponse


logger = logging.getLogger(__name__)


def normalize_name(value):
    """Normalize an application name for reliable matching."""
    value = str(value or "").strip().lower()
    value = re.sub(r"\.(?:lnk|url|exe)$", "", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def contains_phrase(text, phrase):
    """Return True when phrase appears as a complete sequence of words."""
    normalized_text = normalize_name(text)
    normalized_phrase = normalize_name(phrase)
    if not normalized_phrase:
        return False
    return bool(re.search(
        r"(?<!\w)" + re.escape(normalized_phrase) + r"(?!\w)",
        normalized_text
    ))


class ApplicationTool(BaseTool):

    name = "application"
    description = "Discovers and launches installed Windows applications."
    category = "desktop"
    capabilities = ("application_launch",)

    START_MENU_ENVIRONMENTS = (
        ("PROGRAMDATA", "Microsoft", "Windows", "Start Menu", "Programs"),
        ("APPDATA", "Microsoft", "Windows", "Start Menu", "Programs"),
    )

    def __init__(self):
        self.applications = {}
        self.folders = {
            "files and docs": Path.home() / "OneDrive" / "files and docs",
            "documents": Path.home() / "Documents",
            "downloads": Path.home() / "Downloads",
        }
        self.launch_phrases = (
            "open", "open up", "launch", "start", "run",
            "bring up", "pull up", "fire up"
        )
        self.refresh_applications()

    def refresh_applications(self):
        """Rebuild the local application catalogue from Windows sources."""
        discovered = {}

        if sys.platform == "win32":
            self._discover_start_apps(discovered)
            self._discover_start_menu_shortcuts(discovered)
            self._discover_app_paths(discovered)
            self._discover_uninstall_registry(discovered)
            self._discover_path_executables(discovered)

        # Retain common names as matching aliases only. Actual launch targets
        # must still be discovered on this computer.
        aliases = {
            "notepad": ("notepad", "windows notepad"),
            "calculator": ("calculator", "calc", "windows calculator"),
            "word": ("word", "microsoft word"),
            "excel": ("excel", "microsoft excel"),
            "powerpoint": ("powerpoint", "microsoft powerpoint"),
            "opera": ("opera", "opera browser"),
            "spotify": ("spotify",),
            "whatsapp": ("whatsapp", "whatsapp desktop"),
            "python": ("python", "python interpreter"),
            "idle": ("idle", "python idle"),
        }

        for key, names in aliases.items():
            candidates = [
                info for normalized, info in discovered.items()
                if normalized == key
                or normalized == "microsoft " + key
                or normalized.endswith(" " + key)
            ]
            for info in candidates:
                info["aliases"].update(names)
            # Do not create a fake app entry if the app is not installed.

        self.applications = discovered
        logger.info("Discovered %s installed applications.", len(discovered))
        return discovered

    def _add_application(self, discovered, name, target, kind):
        name = str(name or "").strip()
        normalized = normalize_name(name)
        if not normalized or not target:
            return

        existing = discovered.get(normalized)
        if existing:
            # Prefer an AppsFolder identity for packaged applications;
            # otherwise keep the first valid, directly launchable target.
            if existing.get("kind") == "shortcut" and kind == "app_id":
                existing.update({"target": target, "kind": kind})
            return

        discovered[normalized] = {
            "name": name,
            "target": str(target),
            "kind": kind,
            "aliases": {name},
        }

    def _discover_start_apps(self, discovered):
        """Discover packaged and registered Start-menu applications."""
        command = (
            "Get-StartApps | Select-Object Name, AppID | "
            "ConvertTo-Json -Compress"
        )
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive",
                 "-Command", command],
                capture_output=True,
                text=True,
                timeout=12,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode != 0 or not result.stdout.strip():
                return

            records = json.loads(result.stdout)
            if isinstance(records, dict):
                records = [records]
            for record in records:
                if isinstance(record, dict):
                    self._add_application(
                        discovered,
                        record.get("Name"),
                        record.get("AppID"),
                        "app_id",
                    )
        except (OSError, subprocess.SubprocessError, ValueError, TypeError) as error:
            logger.debug("Start Apps discovery unavailable: %s", error)

    def _discover_start_menu_shortcuts(self, discovered):
        """Index installed Start Menu shortcuts, including per-user shortcuts."""
        for variable, *parts in self.START_MENU_ENVIRONMENTS:
            root = os.environ.get(variable)
            if not root:
                continue
            directory = Path(root).joinpath(*parts)
            if not directory.is_dir():
                continue
            try:
                for shortcut in directory.rglob("*"):
                    if shortcut.is_file() and shortcut.suffix.lower() in (".lnk", ".url"):
                        self._add_application(
                            discovered, shortcut.stem, shortcut, "shortcut"
                        )
            except OSError as error:
                logger.debug("Could not scan Start Menu %s: %s", directory, error)

    def _discover_app_paths(self, discovered):
        """Read Windows App Paths entries for applications outside PATH."""
        if sys.platform != "win32":
            return
        try:
            import winreg
        except ImportError:
            return

        locations = (
            (winreg.HKEY_CURRENT_USER,
             r"Software\Microsoft\Windows\CurrentVersion\App Paths"),
            (winreg.HKEY_LOCAL_MACHINE,
             r"Software\Microsoft\Windows\CurrentVersion\App Paths"),
        )
        for hive, key_path in locations:
            try:
                with winreg.OpenKey(hive, key_path) as root:
                    index = 0
                    while True:
                        try:
                            subkey_name = winreg.EnumKey(root, index)
                            index += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(root, subkey_name) as subkey:
                                executable, _ = winreg.QueryValueEx(subkey, None)
                            path = Path(os.path.expandvars(executable.strip('"')))
                            if path.is_file():
                                self._add_application(
                                    discovered, path.stem, path, "executable"
                                )
                        except OSError:
                            continue
            except OSError:
                continue

    def _discover_uninstall_registry(self, discovered):
        """Discover traditional desktop apps from Windows uninstall records."""
        if sys.platform != "win32":
            return
        try:
            import winreg
        except ImportError:
            return

        registry_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
        views = (
            getattr(winreg, "KEY_WOW64_64KEY", 0),
            getattr(winreg, "KEY_WOW64_32KEY", 0),
        )
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in views:
                try:
                    root = winreg.OpenKey(
                        hive, registry_path, 0, winreg.KEY_READ | view
                    )
                except OSError:
                    continue
                with root:
                    index = 0
                    while True:
                        try:
                            subkey_name = winreg.EnumKey(root, index)
                            index += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(root, subkey_name) as subkey:
                                display_name, _ = winreg.QueryValueEx(
                                    subkey, "DisplayName"
                                )
                                display_icon, _ = winreg.QueryValueEx(
                                    subkey, "DisplayIcon"
                                )
                            raw_icon = os.path.expandvars(str(display_icon))
                            quoted = re.match(r'^\s*"([^"]+)"', raw_icon)
                            executable_text = (
                                quoted.group(1) if quoted
                                else raw_icon.split(",", 1)[0].strip()
                            )
                            executable = Path(executable_text.strip('"'))
                            if (
                                display_name
                                and executable.suffix.lower() == ".exe"
                                and executable.is_file()
                            ):
                                self._add_application(
                                    discovered, display_name, executable,
                                    "executable"
                                )
                        except (OSError, ValueError, TypeError):
                            continue

    def _discover_path_executables(self, discovered):
        """Index executable names already exposed through PATH."""
        extensions = {".exe", ".com"}
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            if not directory:
                continue
            try:
                folder = Path(directory.strip('"'))
                if not folder.is_dir():
                    continue
                for executable in folder.iterdir():
                    if executable.is_file() and executable.suffix.lower() in extensions:
                        self._add_application(
                            discovered, executable.stem, executable, "executable"
                        )
            except OSError:
                continue

    def can_handle(self, query):
        if not query:
            return False
        text = str(query).strip().lower()
        if not any(
            text == phrase or text.startswith(phrase + " ")
            for phrase in self.launch_phrases
        ):
            return False

        target = self._extract_target(text)
        if not target:
            return False
        if self._find_application(target):
            return True
        if any(contains_phrase(target, folder) for folder in self.folders):
            return True
        return (
            contains_phrase(target, "file explorer")
            or normalize_name(target) == "explorer"
        )

    def _extract_target(self, text):
        for phrase in sorted(self.launch_phrases, key=len, reverse=True):
            if text == phrase:
                return ""
            if text.startswith(phrase + " "):
                return text[len(phrase):].strip(" .!?")
        return ""

    def _find_application(self, target):
        normalized = normalize_name(target)
        if not normalized:
            return None

        direct = self.applications.get(normalized)
        if direct:
            return direct

        matches = []
        for info in self.applications.values():
            for alias in info.get("aliases", ()):
                if normalize_name(alias) == normalized:
                    matches.append(info)
                    break

        # A partial name is accepted only when it identifies one app.
        if not matches:
            for info in self.applications.values():
                name = normalize_name(info.get("name"))
                if name and (name.startswith(normalized + " ") or
                             normalized.startswith(name + " ")):
                    matches.append(info)

        unique = {item["target"]: item for item in matches}
        return next(iter(unique.values())) if len(unique) == 1 else None

    def execute(self, query):
        text = str(query or "").strip().lower()
        try:
            target = self._extract_target(text)

            for folder_name, folder_path in self.folders.items():
                if contains_phrase(target, folder_name):
                    return self.open_folder(folder_name, folder_path)

            if contains_phrase(target, "file explorer") or normalize_name(target) == "explorer":
                return self.open_file_explorer()

            app = self._find_application(target)
            if not app:
                return ToolResponse.failure(
                    f"I couldn't find an installed application matching '{target}'."
                )
            return self.open_application(app)
        except Exception as error:
            logger.exception("Application control error")
            return ToolResponse.failure(f"I couldn't complete that action: {error}")

    def open_application(self, app):
        name = app["name"]
        target = app["target"]
        kind = app["kind"]
        try:
            if kind == "app_id":
                subprocess.Popen(
                    ["explorer.exe", f"shell:AppsFolder\\{target}"],
                    shell=False
                )
            elif kind == "shortcut":
                if not Path(target).is_file():
                    return ToolResponse.failure(
                        f"The Start Menu shortcut for {name} no longer exists."
                    )
                os.startfile(str(target))
            elif kind == "executable":
                executable = Path(target)
                if not executable.is_file():
                    return ToolResponse.failure(
                        f"The executable for {name} could not be found."
                    )
                subprocess.Popen([str(executable)], shell=False)
            else:
                return ToolResponse.failure(
                    f"I don't have a safe launch target for {name}."
                )

            logger.info("Launched application: %s", name)
            return ToolResponse.success(f"Launching {name}.")
        except (OSError, subprocess.SubprocessError) as error:
            logger.error("Could not launch %s: %s", name, error)
            return ToolResponse.failure(f"I couldn't open {name}: {error}")

    def open_folder(self, name, path):
        if not path.exists():
            return ToolResponse.failure(f"The {name} folder could not be found.")
        try:
            os.startfile(str(path))
            logger.info("Opened folder: %s", path)
            return ToolResponse.success(f"Opening your {name} folder.")
        except OSError as error:
            logger.error("Could not open folder %s: %s", path, error)
            return ToolResponse.failure(f"I couldn't open your {name} folder: {error}")

    def open_file_explorer(self):
        try:
            subprocess.Popen(["explorer.exe"], shell=False)
            logger.info("Opened File Explorer.")
            return ToolResponse.success("Opening File Explorer.")
        except (OSError, subprocess.SubprocessError) as error:
            logger.error("Could not open File Explorer: %s", error)
            return ToolResponse.failure(f"I couldn't open File Explorer: {error}")
