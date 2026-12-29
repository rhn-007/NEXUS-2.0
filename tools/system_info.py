"""
NEXUS System Info Tool

Read-only answers about the PC NEXUS runs on: time, date, battery, CPU,
memory, disk space, uptime, Wi-Fi, running apps and basic specs. It uses
only the standard library, Windows' own system calls and the read-only
tasklist and netsh commands. Nothing is changed.
"""

import csv
import ctypes
import datetime
import io
import logging
import os
import platform
import difflib
import re
import shutil
import subprocess
import sys
import time

from tools.base import BaseTool
from tools.response import ToolResponse


logger = logging.getLogger(__name__)


TOPICS = (
    "time", "date", "battery", "cpu", "memory", "disk", "uptime",
    "network", "apps", "summary", "pc", "app", "usage"
)

# An app name that is safe to compare against process names.
_APP_NAME = re.compile(r"^[a-z0-9][a-z0-9 ._-]{1,28}$")

_NOT_AN_APP = {
    "it", "that", "this", "everything", "anything", "something", "nothing",
    "my pc", "my computer", "my laptop", "my system", "the pc",
    "the computer", "the laptop", "the system"
}

KB = 1024


# ==========================================================
# RECOGNISING QUESTIONS
# ==========================================================

_TRAILING = re.compile(
    r"\s+(?:please|for me|thanks|thank you|right now|now)$"
)

# Checked in this order; the first match in a clause wins.
_PATTERNS = [
    ("time", r"\bwhat time is it(?: right now| now| currently)?$"),
    ("time", r"\bwhat(?:'s| is) the (?:current |local )?time(?: right now| now)?$"),
    ("time", r"\b(?:tell me|give me|do you know|got) the (?:current )?time$"),
    ("date", r"\bwhat(?:'s| is) (?:the |today's |todays )+date$"),
    ("date", r"\bwhat day (?:is it|is today)(?: today)?$"),
    ("date", r"\bwhat is today$"),
    ("date", r"\btoday's date$|\btodays date$"),
    ("battery", r"\bhow much battery\b"),
    ("battery", r"\bbattery (?:level|percentage|percent|left|life|status)\b"),
    ("battery", r"\bwhat(?:'s| is) my battery\b"),
    ("battery", r"\b(?:status|state|level|percentage|percent) of my battery\b"),
    ("battery", r"^(?:what(?:'s| is)|how(?:'s| is)|show me|check|tell me)(?: about)? (?:the |my )?battery(?: now| right now| status| level)?$"),
    ("battery", r"\bis (?:my|the|this) \w+ (?:charging|plugged in)$"),
    ("summary", r"\bhow(?:'s| is) (?:my |the |this )?(?:pc|computer|laptop|system|machine) (?:doing|running|performing)\b"),
    ("summary", r"^how(?:'s| is) (?:my |the |this )?(?:pc|computer|laptop|machine)$"),
    ("summary", r"^(?:check|scan|check up on|look at)(?: on)? (?:my |the |this )?(?:pc|computer|laptop|machine)(?: out)?$"),
    ("summary", r"\b(?:pc|computer|laptop|system|machine) (?:performance|health)\b"),
    ("summary", r"\b(?:performance|health) of (?:my |the |this )?(?:pc|computer|laptop|system|machine)\b"),
    ("summary", r"\bis my (?:pc|computer|laptop|system|machine) (?:running |being )?(?:slow|laggy|lagging|okay|ok|fine)\b"),
    ("summary", r"\b(?:system|pc|computer) (?:info|status|summary)$"),
    ("pc", r"\bwhat (?:pc|computer|laptop) is this\b"),
    ("pc", r"\b(?:find|get|show|tell me)\b.*\b(?:cpu|processor)\b"),
    ("pc", r"\b(?:cpu|processor)\b.*\b(?:info|information|details|specs?)\b"),
    ("pc", r"\bwhat (?:version of )?windows\b|\bwhich windows\b"),
    ("pc", r"\b(?:pc|system|computer|laptop|machine)(?:'s)? specs\b|\bmy specs\b"),
    ("pc", r"\b(?:specs?|specifications?)\b.*\b(?:pc|computer|laptop|system|machine)\b"),
    ("pc", r"\bwhat (?:cpu|processor) do i have\b"),
    ("pc", r"\bwhat(?:'s| is) my (?:pc|computer|laptop) (?:name|called)\b"),
    ("cpu", r"\b(?:cpu|processor)\b.*\b(?:usage|load|using|busy)\b"),
    ("cpu", r"\bhow busy is my (?:cpu|processor)\b"),
    ("memory", r"\bhow much (?:ram|memory)\b"),
    ("memory", r"\b(?:ram|memory)\b.*\b(?:info|information|details|specs?)\b"),
    ("memory", r"\b(?:ram|memory)\b.*\b(?:usage|left|free|used|using|available)\b"),
    ("disk", r"\bhow much (?:disk |storage |free |hard drive )?space\b"),
    ("disk", r"\b(?:disk|drive|storage|ssd)\b.*\b(?:space|left|free|full|usage)\b"),
    ("uptime", r"\bhow long (?:has|have) (?:my|this|the) (?:pc|computer|laptop|system|machine) been (?:on|running|up|turned on)\b"),
    ("uptime", r"\buptime\b"),
    ("network", r"\b(?:which|what) (?:wi-?fi|network)\b"),
    ("network", r"\bwi-?fi\b.*\b(?:connected|name|network|using)\b"),
    ("usage", r"\banything else\b.*\b(?:pc|computer|laptop|machine)\b"),
    ("usage", r"\bwhat else\b.*\b(?:know|should|need)\b.*\b(?:pc|computer|laptop|machine)\b"),
    ("usage", r"\bwhat(?:'s| is) slowing (?:down )?(?:my |the |this )?(?:pc|computer|laptop|machine)\b"),
    ("usage", r"\bwhy is (?:my |the |this )?(?:pc|computer|laptop|machine) (?:so )?(?:slow|laggy|lagging)\b"),
    ("apps", r"\b(?:what|which)(?: all| are| the)* (?:apps|programs|applications)\b.*\b(?:running|open|opened)\b"),
    ("apps", r"\b(?:apps|programs|applications) (?:that )?(?:are )?(?:currently )?(?:running|open)\b"),
    ("apps", r"\bwhat(?:'s| is) (?:currently )?running\b"),
    ("apps", r"\bshow (?:the |my )?running (?:apps|programs|applications)\b"),
]

_COMPILED = [(topic, re.compile(pattern)) for topic, pattern in _PATTERNS]

_IS_RUNNING = re.compile(
    r"\b(?:is|check if|check whether|see if) "
    r"(?P<app>[a-z0-9][a-z0-9 ._-]{0,27}?) (?:is )?(?:running|open)\b"
)

_TYPED = re.compile(r"^system info (?P<topic>[a-z]+)(?: (?P<value>.+))?$")

_CLAUSE_SPLIT = re.compile(r"\s*(?:;|,|\band\b|\bthen\b|\bplus\b)\s*")


# Words worth repairing when speech or typing garbles them ("sunning").
_VOCAB = (
    "running", "battery", "storage", "processor", "computer",
    "specifications", "applications", "programs", "connected"
)

_DATE_AND_TIME = re.compile(
    r"\b(?:date and time|time and date)(?: right now| now| today)?$"
)


# Both readings named together, which clause splitting would break apart.
_CPU_AND_MEMORY = re.compile(
    r"^(?:(?:check|show(?: me)?|tell me|what(?:'s| is| are)) )?(?:on )?(?:(?:my|the) )?"
    r"(?:cpu|processor|ram|memory) and (?:(?:my|the) )?(?:cpu|processor|ram|memory)"
    r"(?: usage)?(?: right now| now)?$"
)
_CHECK_ONE = re.compile(
    r"^(?:check|show(?: me)?) (?:on )?(?:my |the )?(?P<word>cpu|processor|ram)$"
)


def _repair(text):

    words = []

    for word in text.split(" "):

        if len(word) >= 6 and word.isalpha() and word not in _VOCAB:

            close = difflib.get_close_matches(word, _VOCAB, 1, 0.85)

            if close:
                word = close[0]

        words.append(word)

    return " ".join(words)


def _normal(text):

    lowered = str(text or "").lower().replace("’", "'")

    return _repair(re.sub(r"\s+", " ", lowered).strip(" .!?,"))


# "the battery life of an iphone" or "uptime of aws" is about something
# else, not this PC. "of my", "in the background", "in total" still are.
_OTHER_SUBJECT = re.compile(
    r"\b(?:of|in)\s+(?!"
    r"(?:my|this|your|our)\b"
    r"|the (?:background|pc|computer|laptop|system|machine|taskbar|tray)\b"
    r"|(?:pc|computer|laptop|total|use|general|background)\b"
    r")\w+"
)

_ABOUT_THIS_PC = {
    "battery", "summary", "pc", "cpu", "memory", "uptime", "apps", "usage"
}


def _topic_for_clause(clause):

    clause = clause.strip(" .!?,")

    while _TRAILING.search(clause):
        clause = _TRAILING.sub("", clause)

    for topic, pattern in _COMPILED:

        if pattern.search(clause):

            if topic in _ABOUT_THIS_PC and _OTHER_SUBJECT.search(clause):
                continue

            return topic, ""

    running = _IS_RUNNING.search(clause)

    if running:

        app = running.group("app").strip()

        if app not in _NOT_AN_APP and _APP_NAME.match(app):
            return "app", app

    return None


def detect_topics(text):
    """
    Questions about the PC found in a sentence, in order: a list of
    (topic, value) pairs. value is only used for 'app'. Empty when the
    text is not about the PC.
    """

    lowered = _normal(text)

    typed = _TYPED.match(lowered)

    if typed:

        topic = typed.group("topic")
        value = (typed.group("value") or "").strip()

        if topic == "app":
            return [("app", value)] if _APP_NAME.match(value) else []

        if topic in TOPICS and topic != "app" and not value:
            return [(topic, "")]

        return []

    if _DATE_AND_TIME.search(lowered):
        return [("date", ""), ("time", "")]

    if (_CPU_AND_MEMORY.search(lowered) and re.search(r"\bcpu\b|\bprocessor\b", lowered)
            and re.search(r"\bram\b|\bmemory\b", lowered)):
        return [("cpu", ""), ("memory", "")]

    one = _CHECK_ONE.match(lowered)
    if one:
        return [("memory" if one.group("word") == "ram" else "cpu", "")]

    found = []

    for clause in _CLAUSE_SPLIT.split(lowered):

        result = _topic_for_clause(clause)

        if result and result not in found:
            found.append(result)

    return found


# ==========================================================
# WORDING
# ==========================================================

def format_size(value):

    gigabytes = value / (1024 ** 3)

    if gigabytes >= 100:
        return f"{gigabytes:.0f} GB"

    if gigabytes >= 1:
        return f"{gigabytes:.1f} GB"

    return f"{value / (1024 ** 2):.0f} MB"


def _plural(count, word):

    return f"{count} {word}{'' if count == 1 else 's'}"


def format_duration(seconds):

    seconds = int(seconds)

    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60

    if days:

        parts = [_plural(days, "day")]

        if hours:
            parts.append(_plural(hours, "hour"))

        return " ".join(parts)

    if hours:

        parts = [_plural(hours, "hour")]

        if minutes:
            parts.append(_plural(minutes, "minute"))

        return " ".join(parts)

    return _plural(minutes, "minute")


def format_time(now):

    hour = now.hour % 12 or 12

    return f"{hour}:{now.minute:02d} {'AM' if now.hour < 12 else 'PM'}"


def format_date(now):

    return f"{now:%A}, {now.day} {now:%B} {now.year}"


def describe_battery(info):

    if info is None:
        return "I couldn't read the battery."

    if not info.get("has_battery"):

        return (
            "No battery detected. This looks like a desktop on mains power."
        )

    percent = info.get("percent")

    if percent is None:
        return "I couldn't read the battery level."

    if info.get("charging"):
        return f"Battery is at {percent}% and charging."

    text = f"Battery is at {percent}%, not charging"

    seconds_left = info.get("seconds_left")

    if seconds_left:
        return text + f", about {format_duration(seconds_left)} left."

    return text + "."


def describe_cpu(percent):

    if percent is None:
        return "I couldn't read the CPU usage."

    return f"CPU usage is {percent:.0f}%."


def describe_memory(memory):

    if not memory:
        return "I couldn't read the memory usage."

    used = memory["total"] - memory["available"]
    percent = round(used / memory["total"] * 100)

    return (
        f"Using {format_size(used)} of {format_size(memory['total'])} RAM "
        f"({percent}%). {format_size(memory['available'])} free."
    )


def describe_disks(disks):

    if not disks:
        return "I couldn't read the disk space."

    return ". ".join(
        f"{letter}: {format_size(free)} free of {format_size(total)}"
        for letter, total, free in disks[:4]
    ) + "."


def describe_uptime(seconds):

    if seconds is None:
        return "I couldn't read how long the PC has been on."

    return f"Your PC has been on for {format_duration(seconds)}."


def describe_network(info):

    if info is None:
        return "I couldn't check the network."

    if info.get("connected") and info.get("ssid"):
        return f'You\'re connected to the Wi-Fi network "{info["ssid"]}".'

    return (
        "You're not connected to Wi-Fi. You may be on a cable or offline."
    )


# Processes that are always running and not worth listing as apps.
_BACKGROUND = {
    "system", "system idle process", "registry", "memcompression", "dwm",
    "csrss", "svchost", "smss", "wininit", "winlogon", "services", "lsass",
    "fontdrvhost", "sihost", "taskhostw", "ctfmon", "searchhost",
    "runtimebroker", "textinputhost", "conhost", "tasklist", "python",
    "pythonw", "secure system", "wmiprvse", "audiodg", "ollama",
    "ollama app", "ollama_llama_server"
}

_FRIENDLY_NAMES = {
    "msedge": "Edge", "chrome": "Chrome", "opera": "Opera",
    "firefox": "Firefox", "code": "VS Code", "explorer": "File Explorer",
    "spotify": "Spotify", "whatsapp": "WhatsApp", "discord": "Discord",
    "notepad": "Notepad", "excel": "Excel", "winword": "Word",
    "powerpnt": "PowerPoint", "teams": "Teams", "zoom": "Zoom"
}


def _stem(image):

    return re.sub(r"\.exe$", "", image.strip(), flags=re.IGNORECASE).lower()


def describe_apps(processes):

    if not processes:
        return "I couldn't read the running apps."

    ranked = sorted(
        (
            (stem, kilobytes)
            for stem, kilobytes in (
                (_stem(image), kb) for image, kb in processes.items()
            )
            if stem not in _BACKGROUND
        ),
        key=lambda item: item[1],
        reverse=True
    )

    if not ranked:
        return "I couldn't see any apps running."

    listed = ", ".join(
        f"{_FRIENDLY_NAMES.get(stem, stem.replace('-', ' ').title())} "
        f"{format_size(kilobytes * KB)}"
        for stem, kilobytes in ranked[:5]
    )

    return f"Using the most memory: {listed}."


_HEAVY_KB = 2 * 1024 * 1024  # an app using 2 GB or more is worth mentioning


def _ranked_apps(processes):

    return sorted(
        (
            (stem, kilobytes)
            for stem, kilobytes in (
                (_stem(image), kb) for image, kb in processes.items()
            )
            if stem not in _BACKGROUND
        ),
        key=lambda item: item[1],
        reverse=True
    )


def _app_label(stem):

    return _FRIENDLY_NAMES.get(stem, stem.replace("-", " ").title())


def describe_usage(processes):
    """
    (screen text, spoken text): what is using the PC's memory. The screen
    gets the top five apps; speech only mentions the heavy ones.
    """

    if not processes:

        text = "I couldn't read what the apps are using."

        return text, text

    ranked = _ranked_apps(processes)

    if not ranked:

        text = "I couldn't see any apps running."

        return text, text

    screen = describe_apps(processes)

    heavy = [(stem, kb) for stem, kb in ranked if kb >= _HEAVY_KB][:3]

    if not heavy:

        return screen, "Nothing is hogging memory right now. Your apps look light."

    names = ", ".join(
        f"{_app_label(stem)} ({format_size(kb * KB)})" for stem, kb in heavy
    )

    spoken = (
        f"The heaviest on memory: {names}. "
        "Closing what you don't need would free it up."
    )

    return screen, spoken


def describe_app_running(name, processes):

    if processes is None:
        return "I couldn't check the running apps."

    wanted = _stem(name)

    running = any(wanted in _stem(image) for image in processes)

    if running:
        return f"Yes, {name.strip().title()} is running."

    return f"No, I don't see {name.strip()} running."


def describe_pc(info, memory=None):

    if not info:
        return "I couldn't read the PC details."

    text = f"This is {info.get('name') or 'your PC'}"

    if info.get("os"):
        text += f", running {info['os']}"

    if info.get("cpu"):

        cores = f" ({info['cores']} cores)" if info.get("cores") else ""
        text += f", with a {info['cpu']}{cores}"

    if memory:
        text += f" and {format_size(memory['total'])} of RAM"

    return text + "."


def _used_fraction(memory):

    if not memory or not memory.get("total"):
        return None

    return (memory["total"] - memory["available"]) / memory["total"]


def describe_summary(cpu, memory, battery, disks):
    """What NEXUS says out loud: only the things worth knowing."""

    problems = []
    advice = []
    tight = []

    if cpu is not None and cpu >= 85:
        problems.append(f"CPU is very busy ({cpu:.0f}%)")
        advice.append("Something is using a lot of processing power, so it may feel slow.")

    used = _used_fraction(memory)

    if used is not None and used >= 0.9:
        problems.append("memory is nearly full")
        advice.append("Closing some apps would free up memory.")

    elif used is not None and used >= 0.8:
        tight.append("memory is getting full")

    if (
        battery and battery.get("has_battery")
        and battery.get("percent") is not None
        and battery["percent"] <= 20
        and not battery.get("charging")
    ):
        problems.append(f"battery is low ({battery['percent']}%)")
        advice.append("You should plug in soon.")

    disk_advice = False

    for letter, total, free in disks or []:

        if not total:
            continue

        if free / total < 0.1:
            problems.append(f"{letter}: is almost full, only {format_size(free)} free")
            disk_advice = True

        elif free / total < 0.2:
            tight.append(f"{letter}: is getting tight on space")

    if disk_advice:
        advice.append("Clearing some space will help Windows run smoothly.")

    if problems:

        text = "Heads up: " + ", ".join(problems) + "."

        if advice:
            text += " " + " ".join(advice)

        if tight:
            text += " Also, " + " and ".join(tight) + "."

        return text

    if tight:
        return "Mostly fine, but " + " and ".join(tight) + "."

    return "Everything looks fine."


def describe_explanation(topic, cpu, memory, battery, disks):
    """Why the last reading does or doesn't matter, from the real numbers."""

    used = _used_fraction(memory)

    if topic in ("summary", "usage", "apps"):

        return describe_summary(cpu, memory, battery, disks)

    if topic == "disk":

        worst = None

        for letter, total, free in disks or []:

            if total and (worst is None or free / total < worst[1]):
                worst = (letter, free / total, free)

        if worst is None:
            return "I couldn't read the disks to say."

        if worst[1] < 0.1:
            return (
                f"Yes, that matters. {worst[0]}: has only {format_size(worst[2])} "
                "free. Windows needs room for updates and its page file, so "
                "it can slow down or fail to update. Delete big files, empty "
                "the Recycle Bin or run Disk Cleanup."
            )

        if worst[1] < 0.2:
            return f"It's getting tight on {worst[0]}:, so keep an eye on it, but it's not a problem yet."

        return "No, your disk space looks healthy."

    if topic == "memory":

        if used is None:
            return "I couldn't read the memory to say."

        if used >= 0.9:
            return "Yes. Memory is nearly full, so Windows will slow down. Close some apps."

        if used >= 0.8:
            return "It's getting full, but it's fine for now."

        return "No, memory looks fine."

    if topic == "cpu":

        if cpu is not None and cpu >= 85:
            return "Yes, the CPU is very busy, so things may feel slow. Check what is running."

        return "No, the CPU load is normal."

    if topic == "battery":

        if not battery or not battery.get("has_battery"):
            return "There's no battery on this PC, so nothing to worry about."

        if battery.get("percent") is not None and battery["percent"] <= 20 and not battery.get("charging"):
            return "Yes, the battery is low and it isn't charging. Plug in soon."

        return "No, the battery is fine."

    return "Nothing worrying there."


def describe_summary_screen(cpu, memory, battery, disks, uptime=None):
    """The full readout shown on screen (not spoken)."""

    lines = []

    spoken = describe_summary(cpu, memory, battery, disks)

    lines.append(spoken if spoken.startswith("Heads up") else "PC status: " + spoken)

    if cpu is not None:
        lines.append(f"CPU: {cpu:.0f}%")

    used = _used_fraction(memory)

    if used is not None:

        in_use = memory["total"] - memory["available"]
        lines.append(
            f"Memory: {used * 100:.0f}% used "
            f"({format_size(in_use)} of {format_size(memory['total'])})"
        )

    if battery and battery.get("has_battery") and battery.get("percent") is not None:

        state = "charging" if battery.get("charging") else "on battery"
        lines.append(f"Battery: {battery['percent']}% ({state})")

    for letter, total, free in (disks or [])[:4]:
        lines.append(f"{letter}: {format_size(free)} free of {format_size(total)}")

    if uptime is not None:
        lines.append(f"Uptime: {format_duration(uptime)}")

    return "\n".join(lines)


# ==========================================================
# READING THE PC
# ==========================================================

def _kernel32():

    windll = getattr(ctypes, "windll", None)

    return getattr(windll, "kernel32", None) if windll else None


class SystemReader:
    """Reads the real PC. Methods return None when they cannot."""

    def _windows(self):

        return sys.platform == "win32"

    def _run(self, command):

        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )

    def now(self):

        return datetime.datetime.now()

    def battery(self):

        if not self._windows():
            return None

        class PowerStatus(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", ctypes.c_ubyte),
                ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte),
                ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", ctypes.c_ulong),
                ("BatteryFullLifeTime", ctypes.c_ulong)
            ]

        status = PowerStatus()

        if not _kernel32().GetSystemPowerStatus(ctypes.byref(status)):
            return None

        return {
            "has_battery": (
                not (status.BatteryFlag & 128) and status.BatteryFlag != 255
            ),
            "percent": (
                status.BatteryLifePercent
                if status.BatteryLifePercent != 255 else None
            ),
            "charging": status.ACLineStatus == 1,
            "seconds_left": (
                None if status.BatteryLifeTime == 0xFFFFFFFF
                else status.BatteryLifeTime
            )
        }

    def memory(self):

        if not self._windows():
            return None

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)
            ]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)

        if not _kernel32().GlobalMemoryStatusEx(ctypes.byref(status)):
            return None

        return {
            "total": status.ullTotalPhys,
            "available": status.ullAvailPhys
        }

    def cpu_percent(self):

        if not self._windows():
            return None

        kernel32 = _kernel32()

        class FileTime(ctypes.Structure):
            _fields_ = [
                ("low", ctypes.c_ulong),
                ("high", ctypes.c_ulong)
            ]

        def sample():

            idle, kernel, user = FileTime(), FileTime(), FileTime()

            if not kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return None

            def number(value):
                return (value.high << 32) | value.low

            # Kernel time already includes idle time.
            return number(idle), number(kernel) + number(user)

        first = sample()

        if first is None:
            return None

        time.sleep(0.5)

        second = sample()

        if second is None:
            return None

        total = second[1] - first[1]

        if total <= 0:
            return None

        return max(0.0, min(100.0, (1 - (second[0] - first[0]) / total) * 100))

    def disks(self):

        if not self._windows():
            return None

        kernel32 = _kernel32()

        drives = []

        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":

            root = f"{letter}:\\"

            if not os.path.exists(root):
                continue

            # 3 means a fixed disk; skip CD drives, USB sticks and shares.
            if kernel32.GetDriveTypeW(root) != 3:
                continue

            try:
                usage = shutil.disk_usage(root)
            except OSError:
                continue

            drives.append((letter, usage.total, usage.free))

        return drives or None

    def uptime_seconds(self):

        if not self._windows():
            return None

        kernel32 = _kernel32()

        kernel32.GetTickCount64.restype = ctypes.c_ulonglong

        return kernel32.GetTickCount64() / 1000

    def pc_info(self):

        info = {"name": platform.node(), "cores": os.cpu_count()}

        try:

            build = sys.getwindowsversion().build

            info["os"] = (
                f"{'Windows 11' if build >= 22000 else 'Windows 10'} "
                f"(build {build})"
            )

        except AttributeError:

            info["os"] = platform.platform()

        try:

            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            ) as key:

                info["cpu"] = re.sub(
                    r"\s+", " ",
                    winreg.QueryValueEx(key, "ProcessorNameString")[0]
                ).strip()

        except Exception:

            info["cpu"] = platform.processor() or None

        return info

    def network(self):

        if not self._windows():
            return None

        try:
            output = self._run(
                ["netsh", "wlan", "show", "interfaces"]
            ).stdout
        except Exception:
            return None

        state = re.search(r"^\s*State\s*:\s*(.+)$", output, re.MULTILINE)
        ssid = re.search(r"^\s*SSID\s*:\s*(.+)$", output, re.MULTILINE)

        if state and state.group(1).strip().lower() == "connected" and ssid:

            return {"connected": True, "ssid": ssid.group(1).strip()}

        return {"connected": False}

    def processes(self):
        """Memory in KB per program, summed over its processes."""

        if not self._windows():
            return None

        try:
            output = self._run(["tasklist", "/FO", "CSV", "/NH"]).stdout
        except Exception:
            return None

        totals = {}

        for row in csv.reader(io.StringIO(output)):

            if len(row) < 5:
                continue

            digits = re.sub(r"\D", "", row[4])

            image = row[0].strip().lower()

            totals[image] = totals.get(image, 0) + (int(digits) if digits else 0)

        return totals or None


# ==========================================================
# THE TOOL
# ==========================================================

class SystemInfoTool(BaseTool):

    name = "system"

    description = (
        "Answers read-only questions about this PC: time, date, battery, "
        "CPU, memory, disk, uptime, Wi-Fi, running apps and specs."
    )
    category = "system"
    capabilities = ("system_read",)
    metadata = {"read_only": True}

    def __init__(self, reader=None):

        self.reader = reader or SystemReader()

    def can_handle(self, query):

        return bool(query) and bool(detect_topics(query))

    def execute(self, query):

        topics = detect_topics(query)

        if not topics:

            return ToolResponse.failure(
                "I'm not sure what you'd like to know about the PC."
            )

        try:

            pairs = [self.answer_pair(topic, value) for topic, value in topics]

        except Exception as error:

            logger.warning("System info failed: %s", error)

            return ToolResponse.failure(
                "I couldn't read that from the PC."
            )

        shown = "\n".join(pair[0] for pair in pairs) if any(
            "\n" in pair[0] for pair in pairs
        ) else " ".join(pair[0] for pair in pairs)

        spoken = " ".join(pair[1] for pair in pairs)

        data = {"spoken": spoken} if spoken != shown else None

        return ToolResponse.success(shown, data)

    def answer_pair(self, topic, value=""):
        """(text for the screen, text to say out loud)."""

        if topic == "summary":

            reader = self.reader
            cpu, memory = reader.cpu_percent(), reader.memory()
            battery, disks = reader.battery(), reader.disks()

            return (
                describe_summary_screen(
                    cpu, memory, battery, disks, reader.uptime_seconds()
                ),
                describe_summary(cpu, memory, battery, disks),
            )

        if topic == "usage":

            return describe_usage(self.reader.processes())

        text = self.answer(topic, value)

        return text, text

    def answer(self, topic, value=""):

        reader = self.reader

        if topic == "time":
            return f"It's {format_time(reader.now())}."

        if topic == "date":
            return f"Today is {format_date(reader.now())}."

        if topic == "battery":
            return describe_battery(reader.battery())

        if topic == "cpu":
            return describe_cpu(reader.cpu_percent())

        if topic == "memory":
            return describe_memory(reader.memory())

        if topic == "disk":
            return describe_disks(reader.disks())

        if topic == "uptime":
            return describe_uptime(reader.uptime_seconds())

        if topic == "network":
            return describe_network(reader.network())

        if topic == "apps":
            return describe_apps(reader.processes())

        if topic == "pc":
            return describe_pc(reader.pc_info(), reader.memory())

        if topic == "app":
            return describe_app_running(value, reader.processes())

        if topic == "summary":

            return describe_summary(
                reader.cpu_percent(),
                reader.memory(),
                reader.battery(),
                reader.disks()
            )

        if topic == "usage":
            return describe_usage(reader.processes())[0]

        return "I'm not sure what you'd like to know about the PC."
