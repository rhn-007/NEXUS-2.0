"""Thin Win32 layer (ctypes only). All coordinates are physical pixels."""
from __future__ import annotations

from dataclasses import dataclass
import ctypes
import logging
import os
import sys

logger = logging.getLogger(__name__)

DESKTOP_CLASSES = {"Progman", "WorkerW"}
TASKBAR_CLASSES = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
VK = {"escape": 0x1B, "tab": 0x09, "alt": 0x12, "shift": 0x10, "ctrl": 0x11, "h": 0x48, "win": 0x5B, "plus": 0x6B, "minus": 0x6D}


@dataclass(frozen=True)
class Target:
    hwnd: int
    kind: str      # window | desktop | taskbar
    zone: str      # client | caption | resize
    rect: tuple    # (x, y, width, height)


class Win32Desktop:
    def __init__(self):
        if sys.platform != "win32":
            raise OSError("Windows control is only available on Windows.")
        from ctypes import wintypes
        self.w = wintypes
        u = self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        try:  # per-monitor DPI awareness, so pixels mean pixels
            u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except AttributeError:
            u.SetProcessDPIAware()
        H, L, I, B = wintypes.HWND, wintypes.LPARAM, ctypes.c_int, wintypes.BOOL
        for name, args, result in (
            ("WindowFromPoint", [wintypes.POINT], H), ("GetAncestor", [H, wintypes.UINT], H),
            ("GetWindowRect", [H, ctypes.POINTER(wintypes.RECT)], B),
            ("GetClassNameW", [H, wintypes.LPWSTR, I], I), ("IsWindow", [H], B),
            ("IsZoomed", [H], B), ("ShowWindowAsync", [H, I], B),
            ("GetWindowThreadProcessId", [H, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
            ("SetForegroundWindow", [H], B), ("GetForegroundWindow", [], H),
            ("SetWindowPos", [H, H, I, I, I, I, wintypes.UINT], B),
            ("SetCursorPos", [I, I], B), ("GetSystemMetrics", [I], I),
            ("GetAsyncKeyState", [I], wintypes.SHORT),
            ("PostMessageW", [H, wintypes.UINT, wintypes.WPARAM, L], B),
            ("SendMessageTimeoutW", [H, wintypes.UINT, wintypes.WPARAM, L, wintypes.UINT,
                                     wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)], L),
        ):
            function = getattr(u, name)
            function.argtypes, function.restype = args, result

        class MouseInput(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("extra", ctypes.c_size_t)]

        class KeyInput(ctypes.Structure):
            _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

        class Union(ctypes.Union):
            _fields_ = [("mouse", MouseInput), ("key", KeyInput)]

        class Input(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("union", Union)]

        self._Input, self._MouseInput, self._KeyInput, self._Union = Input, MouseInput, KeyInput, Union

    # ---- input --------------------------------------------------------
    def _send(self, item):
        if self.user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(item)) != 1:
            raise OSError("Windows rejected the input (an elevated window may have focus).")

    def _mouse(self, flags, data=0):
        value = self._MouseInput(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
        self._send(self._Input(0, self._Union(mouse=value)))

    def move_cursor(self, x, y):
        self.user32.SetCursorPos(int(x), int(y))
        self._mouse(0x0001)  # zero-length move so drag operations notice

    def button(self, down):
        self._mouse(0x0002 if down else 0x0004)

    def right_click(self):
        self._mouse(0x0008)
        self._mouse(0x0010)

    def keys(self, *names):
        codes = [VK[name] for name in names]

        def key(code, flags):
            self._send(self._Input(1, self._Union(key=self._KeyInput(code, 0, flags, 0, 0))))

        try:
            for code in codes:
                key(code, 0)
        finally:  # never leave Alt or Shift held
            failure = None
            for code in reversed(codes):
                try:
                    key(code, 2)
                except OSError as error:
                    failure = error
            if failure:
                raise failure

    def wheel(self, notches, *, horizontal=False, hwnd=None, point=(0, 0), use_cursor=True):
        delta = int(notches) * 120
        if use_cursor:
            self._mouse(0x01000 if horizontal else 0x0800, delta)
            return
        # The pointer is busy with the other hand: message the window directly.
        # Some applications ignore this.
        x, y = round(point[0]), round(point[1])
        child = self.user32.WindowFromPoint(self.w.POINT(x, y)) or hwnd
        self.user32.PostMessageW(child, 0x020E if horizontal else 0x020A,
                                 (delta & 0xFFFF) << 16, ((y & 0xFFFF) << 16) | (x & 0xFFFF))

    def emergency_keys_down(self):
        """True while Ctrl+Alt+H is physically held."""
        return all(self.user32.GetAsyncKeyState(VK[k]) & 0x8000 for k in ("ctrl", "alt", "h"))

    # ---- screens and windows -----------------------------------------
    def screens(self):
        m = self.user32.GetSystemMetrics
        primary = (0, 0, m(0), m(1))
        return primary, (m(76), m(77), m(78), m(79))

    def window_rect(self, hwnd):
        rect = self.w.RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)

    def target_at(self, point):
        x, y = round(point[0]), round(point[1])
        child = self.user32.WindowFromPoint(self.w.POINT(x, y))
        if not child:
            return None
        hwnd = self.user32.GetAncestor(child, 2)  # GA_ROOT
        rect = hwnd and self.window_rect(hwnd)
        if not rect:
            return None
        name = ctypes.create_unicode_buffer(256)
        self.user32.GetClassNameW(hwnd, name, 256)
        if name.value in DESKTOP_CLASSES:
            return Target(int(hwnd), "desktop", "client", rect)
        if name.value in TASKBAR_CLASSES:
            return Target(int(hwnd), "taskbar", "client", rect)
        result = ctypes.c_size_t()
        answered = self.user32.SendMessageTimeoutW(
            hwnd, 0x0084, 0, ((y & 0xFFFF) << 16) | (x & 0xFFFF), 0x0002, 100,
            ctypes.byref(result))
        code = result.value if answered else 1
        zone = "caption" if code == 2 else "resize" if code in (4, 17) else "client"
        if rect[0] + rect[2] - 24 <= x and rect[1] + rect[3] - 24 <= y and code in (4, 15, 16, 17):
            zone = "resize"
        return Target(int(hwnd), "window", zone, rect)

    def is_window(self, hwnd):
        return bool(self.user32.IsWindow(hwnd))

    def is_maximized(self, hwnd):
        return bool(self.user32.IsZoomed(hwnd))

    def place(self, hwnd, x, y, width, height):
        # no z-order change, no activation, do not block on a hung window
        if not self.user32.SetWindowPos(hwnd, None, x, y, width, height, 0x0004 | 0x0010 | 0x4000):
            raise OSError("The window refused to move (it may run as administrator).")

    def focus(self, hwnd):
        self.user32.SetForegroundWindow(hwnd)

    def foreground(self):
        hwnd = self.user32.GetForegroundWindow()
        if not hwnd:
            return None
        name = ctypes.create_unicode_buffer(256)
        self.user32.GetClassNameW(hwnd, name, 256)
        return None if name.value in DESKTOP_CLASSES | TASKBAR_CLASSES else int(hwnd)

    def maximize(self, hwnd):
        self.user32.ShowWindowAsync(hwnd, 3)

    def minimize(self, hwnd):
        self.user32.ShowWindowAsync(hwnd, 6)

    def restore(self, hwnd):
        self.user32.ShowWindowAsync(hwnd, 9)

    def sensitive_label(self, point):
        """Name of a risky control under the point, using NEXUS's own block list.

        An unreadable control counts as risky, so protection never fails open.
        """
        target = self.target_at(point)
        if target:
            owner = self.w.DWORD()
            self.user32.GetWindowThreadProcessId(target.hwnd, ctypes.byref(owner))
            if owner.value == os.getpid():
                return None  # our own window; asking UI Automation could deadlock Qt
        try:
            from tools.desktop import DesktopControlTool as tool
            from pywinauto import Desktop
            control = Desktop(backend="uia").from_point(round(point[0]), round(point[1]))
            label = tool._normalize_control_name(tool._read_control_name(control))
        except Exception:
            logger.warning("Could not read the control under the hand", exc_info=True)
            return "unverified control"
        risky = label in tool.SENSITIVE_LABELS or any(
            label.startswith(item + " ") for item in tool.SENSITIVE_LABELS)
        return label if risky else None


def create_desktop():
    return Win32Desktop() if os.name == "nt" else None
