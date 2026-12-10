"""
NEXUS desktop interaction.

Uses Windows UI Automation through pywinauto, with its Win32 backend as a
fallback. Actions are deliberately constrained to explicit, understandable
commands; arbitrary shell commands and raw coordinates are never accepted.
"""

import logging
import os
import re
import sys
import threading
import time

from tools.base import BaseTool
from tools.desktop_workflows import DesktopWorkflowMixin
from tools.response import ToolResponse


logger = logging.getLogger(__name__)


class DesktopControlTool(DesktopWorkflowMixin, BaseTool):
    name = "desktop"
    description = "Inspects the active window and performs safe desktop interactions."

    ACTIVE_QUERIES = {
        "what is the active window",
        "what's the active window",
        "which window is active",
        "what app is active",
        "which app is active",
        "identify the active window",
        "show the active window",
        "what is currently open",
        "what is the active foreground window",
        "which foreground window is active",
        "what is the active application",
        "which application is active right now",
    }

    FOREGROUND_QUERIES = {
        "what is the current foreground window",
        "which window currently has focus",
        "what window has focus right now",
        "what is focused right now",
    }

    SHORTCUTS = {
        "select all": "^a",
        "copy": "^c",
        "copy selected text": "^c",
        "paste": "^v",
        "paste text": "^v",
        "cut": "^x",
        "undo": "^z",
        "redo": "^y",
        "save document": "^s",
        "save this document": "^s",
        "save": "^s",
        "save as": "^+s",
        "open document": "^o",
        "open a document": "^o",
        "press enter": "{ENTER}",
        "press tab": "{TAB}",
        "press escape": "{ESC}",
        "press esc": "{ESC}",
        "press backspace": "{BACKSPACE}",
        "press delete": "{DELETE}",
    }

    CLICKABLE_TYPES = {
        "Button", "Menu", "MenuItem", "TabItem", "Hyperlink",
        "CheckBox", "RadioButton", "SplitButton",
    }

    TRANSIENT_WINDOW_TITLES = {"task switching", "task view", "program manager"}

    SENSITIVE_LABELS = {
        "send", "send message", "delete", "delete all", "remove",
        "submit", "publish", "post", "share", "confirm", "purchase",
        "buy", "pay", "place order", "transfer", "sign out",
        "log out", "uninstall",
    }

    def __init__(self):
        self._pending_confirmation = None
        self._window_lock = threading.Lock()
        self._last_external_window = None
        self._monitor_thread = None
        self._monitor_ready = threading.Event()
        self._monitor_stop = threading.Event()
        self._win_event_hook = None
        self._win_event_callback = None
        self._monitor_thread_id = None

    def start_monitoring(self):
        """Track foreground changes outside the NEXUS process."""
        if sys.platform != "win32" or (
            self._monitor_thread and self._monitor_thread.is_alive()
        ):
            return
        self._monitor_stop.clear()
        self._monitor_ready.clear()
        self._monitor_thread = threading.Thread(
            target=self._foreground_monitor,
            name="NEXUS-Foreground-Monitor",
            daemon=True,
        )
        self._monitor_thread.start()
        if not self._monitor_ready.wait(timeout=3):
            logger.warning("Desktop foreground monitor did not initialize in time.")

    def stop_monitoring(self):
        """Stop the foreground event hook and wake its Windows message loop."""
        self._monitor_stop.set()
        thread_id = self._monitor_thread_id
        if sys.platform == "win32" and thread_id:
            try:
                import ctypes
                from ctypes import wintypes

                post_thread_message = ctypes.windll.user32.PostThreadMessageW
                post_thread_message.argtypes = [
                    wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
                ]
                post_thread_message.restype = wintypes.BOOL
                post_thread_message(thread_id, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                logger.debug("Could not wake the foreground monitor.", exc_info=True)

        thread = self._monitor_thread
        if thread and thread.is_alive():
            thread.join(timeout=2)
        self._monitor_thread = None

    def _foreground_monitor(self):
        """Receive foreground-change events on a thread with a real Win32 message loop."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        callback_type = ctypes.WINFUNCTYPE(
            None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
            wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD
        )

        def record_external_window(hwnd):
            try:
                handle = int(hwnd or 0)
                if not handle:
                    return
                title, process_id = self._native_foreground_details(handle)
                if (
                    not title
                    or self._is_nexus_window(handle, process_id)
                    or self._is_transient_window(title)
                ):
                    return
                with self._window_lock:
                    previous = self._last_external_window
                    changed = not previous or previous.get("handle") != handle
                    self._last_external_window = {
                        "handle": handle,
                        "title": title,
                        "process_id": process_id,
                    }
                if changed:
                    logger.info(
                        "Recorded external foreground window: %s (PID %s, HWND %s)",
                        title, process_id, handle
                    )
            except Exception:
                logger.exception("Could not record external foreground window.")

        def on_foreground(_hook, _event, hwnd, _object, _child, _thread, _time):
            record_external_window(hwnd)

        callback = callback_type(on_foreground)
        self._win_event_callback = callback

        # Force creation of this thread's message queue before installing the
        # out-of-context WinEvent hook. Windows delivers those callbacks through
        # the message queue belonging to the thread that installed the hook.
        message = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
        self._monitor_thread_id = int(kernel32.GetCurrentThreadId())

        user32.SetWinEventHook.argtypes = [
            wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE,
            callback_type, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD
        ]
        user32.SetWinEventHook.restype = wintypes.HANDLE
        hook = user32.SetWinEventHook(0x0003, 0x0003, None, callback, 0, 0, 0)
        if not hook:
            self._monitor_ready.set()
            self._monitor_thread_id = None
            logger.error("Windows could not install the foreground-window hook.")
            return

        self._win_event_hook = hook
        self._monitor_ready.set()
        logger.info("Windows foreground-window monitoring is active.")

        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND,
            wintypes.UINT, wintypes.UINT, wintypes.UINT
        ]
        user32.PeekMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = wintypes.LPARAM

        try:
            # Capture the current external window immediately, then keep a
            # lightweight foreground poll as a fallback to WinEvent callbacks.
            # This avoids depending on callback delivery alone.
            while not self._monitor_stop.is_set():
                record_external_window(self._foreground_window_handle())

                while user32.PeekMessageW(
                    ctypes.byref(message), None, 0, 0, 0x0001
                ):
                    if message.message == 0x0012:  # WM_QUIT
                        self._monitor_stop.set()
                        break
                    user32.TranslateMessage(ctypes.byref(message))
                    user32.DispatchMessageW(ctypes.byref(message))

                self._monitor_stop.wait(0.1)
        except Exception:
            logger.exception("Foreground-window monitor loop failed.")
        finally:
            user32.UnhookWinEvent(hook)
            self._win_event_hook = None
            self._win_event_callback = None
            self._monitor_thread_id = None
            logger.info("Windows foreground-window monitoring stopped.")

    def can_handle(self, query):
        if sys.platform != "win32" or not query:
            return False

        text = self._clean(query)
        if (
            text in self.ACTIVE_QUERIES
            or text in self.FOREGROUND_QUERIES
            or self._shortcut_for(text) is not None
            or self._selection_target(query) is not None
            or self._paragraph_selection_index(query) is not None
            or self._line_selection_index(query) is not None
        ):
            return True
        if text == "confirm" and self._pending_confirmation:
            return True
        if re.match(
            r"^(?:please\s+)?replace\s+(?:the\s+)?"
            r"(?:selected|highlighted)\s+(?:text|content|selection)\s+with\s+.+$",
            text,
            re.DOTALL,
        ):
            return True
        if re.match(r"^(?:type|enter text)\s+.+$", text, re.DOTALL):
            return True
        if re.match(r"^(?:click|press button)\s+.+$", text):
            return True
        if re.match(r"^(?:please\s+)?press\s+(?:the\s+)?key\s+.+$", text):
            return True
        if re.match(
            r"^(?:please\s+)?move\s+(?:the\s+)?cursor\s+to\s+"
            r"(?:the\s+)?(?:start|beginning|end)(?:\s+of\s+(?:the\s+)?document)?$",
            text,
        ):
            return True
        if re.match(r"^(?:please\s+)?switch\s+to\s+.+$", text):
            return True
        raw = str(query or "").strip()
        if re.match(
            r"^(?:please\s+)?open\s+(?:the\s+)?(?:document|file)\s+.+$",
            raw, re.IGNORECASE | re.DOTALL,
        ):
            return True
        if re.match(
            r"^(?:please\s+)?save\s+(?:the\s+)?(?:document|file)\s+as\s+.+$",
            raw, re.IGNORECASE | re.DOTALL,
        ):
            return True
        return False

    @classmethod
    def _selection_target(cls, query):
        """Extract the exact text requested by a natural-language selection command."""
        raw = str(query or "").strip()
        descriptor = re.match(
            r"^(?:please\s+)?(?:select|highlight)\s+"
            r"(?:(?:the|this)\s+)?"
            r"(?:word|phrase|text|string|sentence|line|paragraph)(?:\s*:\s*|\s+)",
            raw,
            re.IGNORECASE,
        )
        match = re.match(
            r"^(?:please\s+)?(?:select|highlight)\s+"
            r"(?:(?:the|this)\s+)?"
            r"(?:(?:word|phrase|text|string|sentence|line|paragraph)(?:\s*:\s*|\s+))?"
            r"(.+?)\s*[.!?]*$",
            raw,
            re.IGNORECASE | re.DOTALL,
        )
        if not match:
            return None

        target = match.group(1).strip()
        quoted_target = (
            len(target) >= 2
            and target[0] == target[-1]
            and target[0] in ('"', "'")
        )
        # Only claim explicit text-selection requests. This prevents ordinary
        # prompts such as "select a topic for me" from being routed to desktop.
        if not descriptor and not quoted_target:
            return None
        if target.startswith(":"):
            target = target[1:].strip()

        # Quoted text can include punctuation that should remain part of the
        # exact selection. Unquoted sentence-ending punctuation is discarded.
        if len(target) >= 2 and target[0] == target[-1] and target[0] in ('"', "'"):
            target = target[1:-1]
        else:
            target = target.rstrip(" \t.!?")

        target = re.sub(r"\s+", " ", target).strip()
        if cls._clean(target) in {
            "all", "all text", "all of the text", "everything",
            "everything text", "all content",
        }:
            return None
        return target or None

    @classmethod
    def _paragraph_selection_index(cls, query):
        """Return a zero-based paragraph index for explicit ordinal selection requests."""
        text = cls._clean(query)
        match = re.fullmatch(
            r"(?:please\s+)?(?:select|highlight)\s+"
            r"(?:(?:the|this)\s+)?"
            r"(?:(first|second|third|fourth|fifth|last)|paragraph\s+(\d+))"
            r"\s+paragraph",
            text,
        )
        if not match:
            # Also accept the natural order: "select paragraph 2".
            match = re.fullmatch(
                r"(?:please\s+)?(?:select|highlight)\s+"
                r"paragraph\s+(\d+|first|second|third|fourth|fifth|last)",
                text,
            )
            if not match:
                return None
            value = match.group(1)
        else:
            value = match.group(1) or match.group(2)

        ordinals = {
            "first": 0, "second": 1, "third": 2,
            "fourth": 3, "fifth": 4, "last": -1,
        }
        if value in ordinals:
            return ordinals[value]
        try:
            number = int(value)
        except (TypeError, ValueError):
            return None
        return number - 1 if number > 0 else None

    @staticmethod
    def _clean(query):
        return re.sub(r"\s+", " ", str(query or "").strip().lower()).strip(" .!?")

    @classmethod
    def _shortcut_for(cls, query):
        """Resolve natural variations of common editing actions to shortcuts."""
        text = cls._clean(query)
        if text in cls.SHORTCUTS:
            return cls.SHORTCUTS[text]

        patterns = (
            # Save As is checked before ordinary Save to preserve the longer intent.
            (r"^(?:please\s+)?save\s+(?:(?:the|this|current)\s+)?(?:document|file|copy)\s+as$", "^+s"),
            (r"^(?:please\s+)?save\s+as(?:\s+(?:(?:the|this|current|a)\s+)?(?:document|file|copy))?$", "^+s"),
            (r"^(?:please\s+)?save(?:\s+(?:(?:the|this|my)\s+)?(?:(?:current|open)\s+)?(?:document|file|work|changes))?$", "^s"),
            (r"^(?:select|highlight)\s+(?:all(?:\s+of)?(?:\s+the)?|everything)(?:\s+(?:text|content|items?))?$", "^a"),
            (r"^copy\s+(?:all(?:\s+of)?(?:\s+the)?|everything)(?:\s+(?:text|content|selection))?$", "^a^c"),
            (r"^copy(?:\s+(?:(?:the\s+)?selected))?(?:\s+(?:text|content|selection))?$", "^c"),
            (r"^cut\s+(?:all(?:\s+of)?(?:\s+the)?|everything)(?:\s+(?:text|content|selection))?$", "^a^x"),
            (r"^cut(?:\s+(?:(?:the\s+)?selected))?(?:\s+(?:text|content|selection))?$", "^x"),
            (r"^paste(?:\s+the)?(?:\s+(?:text|content))?$", "^v"),
        )
        for pattern, shortcut in patterns:
            if re.fullmatch(pattern, text):
                return shortcut
        return None

    def execute(self, query):
        """Run every Windows UI operation on a fresh STA COM thread.

        A fresh thread avoids inheriting an incompatible COM apartment from
        the assistant's worker pool. The whole action stays on that thread.
        """
        if sys.platform != "win32":
            return self._execute_action(query)

        result = []
        failure = []

        def worker():
            import ctypes
            # pywinauto checks this process setting when it is first imported.
            # Declare the intended apartment before importing any UIA modules.
            ole32 = ctypes.windll.ole32
            # COINIT_APARTMENTTHREADED = 0x2
            hr = ole32.CoInitializeEx(None, 0x2)
            # S_OK and S_FALSE both mean COM is initialized for this thread.
            if hr not in (0, 1):
                failure.append(
                    f"Windows COM could not initialize an STA thread (HRESULT {hr})."
                )
                return
            try:
                result.append(self._execute_action(query))
            except Exception as error:
                logger.exception("Desktop action failed on STA thread")
                failure.append(str(error))
            finally:
                ole32.CoUninitialize()

        thread = threading.Thread(
            target=worker,
            name="NEXUS-Desktop-STA",
            daemon=True,
        )
        thread.start()
        thread.join()
        if failure:
            return ToolResponse.failure(f"I couldn't initialize desktop interaction: {failure[0]}")
        if not result:
            return ToolResponse.failure("The desktop interaction thread ended without a result.")
        return result[0]

    def _execute_action(self, query):
        text = self._clean(query)
        try:
            if text in self.ACTIVE_QUERIES:
                return self.describe_active_window()

            if text in self.FOREGROUND_QUERIES:
                return self.describe_foreground_window()

            if text == "confirm":
                return self.confirm_pending_click()

            shortcut = self._shortcut_for(text)
            if shortcut:
                return self.send_shortcut(shortcut, text)

            paragraph_index = self._paragraph_selection_index(query)
            if paragraph_index is not None:
                return self.select_paragraph(paragraph_index)

            line_index = self._line_selection_index(query)
            if line_index is not None:
                return self.select_line(line_index)

            raw = str(query or "").strip()
            open_match = re.match(
                r"^(?:please\s+)?open\s+(?:the\s+)?(?:document|file)\s+(.+?)\s*$",
                raw, re.IGNORECASE | re.DOTALL,
            )
            if open_match:
                return self.open_document(open_match.group(1).strip().strip('"'))

            save_as_match = re.match(
                r"^(?:please\s+)?save\s+(?:the\s+)?(?:document|file)\s+as\s+(.+?)\s*$",
                raw, re.IGNORECASE | re.DOTALL,
            )
            if save_as_match:
                return self.save_document_as(save_as_match.group(1).strip().strip('"'))

            key_match = re.match(
                r"^(?:please\s+)?press\s+(?:the\s+)?key\s+(.+)$",
                text,
            )
            if key_match:
                return self.press_key(key_match.group(1))

            cursor_match = re.match(
                r"^(?:please\s+)?move\s+(?:the\s+)?cursor\s+to\s+"
                r"(?:the\s+)?(start|beginning|end)(?:\s+of\s+(?:the\s+)?document)?$",
                text,
            )
            if cursor_match:
                return self.move_cursor(cursor_match.group(1))

            switch_match = re.match(
                r"^(?:please\s+)?switch\s+to\s+(.+)$", raw,
                re.IGNORECASE,
            )
            if switch_match:
                target = switch_match.group(1).strip()
                target = re.sub(r"^(?:the\s+)?(?:window|application)\s+", "", target, flags=re.IGNORECASE)
                return self.switch_to_window(target)

            selection_target = self._selection_target(query)
            if selection_target:
                return self.select_text(selection_target)

            # Preserve the replacement payload's original casing and punctuation.
            raw = str(query).strip()
            replacement = re.match(
                r"^(?:please\s+)?replace\s+(?:the\s+)?"
                r"(?:selected|highlighted)\s+(?:text|content|selection)\s+with\s+(.+?)\s*[.!?]*$",
                raw,
                re.IGNORECASE | re.DOTALL,
            )
            if replacement:
                return self.type_text(replacement.group(1).strip())

            match = re.match(r"^(?:type|enter text)\s+(.+)$", text, re.DOTALL)
            if match:
                # Preserve the original casing and punctuation of the payload.
                raw = str(query).strip()
                payload = re.sub(
                    r"^(?:type|enter text)\s+",
                    "",
                    raw,
                    count=1,
                    flags=re.IGNORECASE,
                )
                return self.type_text(payload)

            match = re.match(r"^(?:click|press button)\s+(.+)$", text)
            if match:
                return self.click_control(match.group(1))

            return ToolResponse.failure("I couldn't identify that desktop action.")
        except Exception as error:
            logger.exception("Desktop interaction failed")
            return ToolResponse.failure(f"I couldn't complete the desktop action: {error}")

    def _desktop(self, backend):
        from pywinauto import Desktop
        return Desktop(backend=backend)

    @staticmethod
    def _foreground_window_handle():
        """Return the HWND Windows currently considers the foreground window."""
        import ctypes
        from ctypes import wintypes

        get_foreground = ctypes.windll.user32.GetForegroundWindow
        get_foreground.restype = wintypes.HWND
        return int(get_foreground() or 0)

    @staticmethod
    def _native_foreground_details(handle):
        """Read the title and owning PID from the HWND using Win32 directly."""
        import ctypes

        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hwnd = wintypes.HWND(handle)
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [
            wintypes.HWND, wintypes.LPWSTR, ctypes.c_int
        ]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD)
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        length = int(user32.GetWindowTextLengthW(hwnd))
        buffer = ctypes.create_unicode_buffer(max(length + 1, 2))
        user32.GetWindowTextW(hwnd, buffer, len(buffer))

        process_id = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
        title = buffer.value.strip()
        pid = int(process_id.value) or None
        return title, pid

    @classmethod
    def _is_transient_window(cls, title):
        normalized = re.sub(r"\s+", " ", str(title or "").strip()).casefold()
        return normalized in cls.TRANSIENT_WINDOW_TITLES

    @staticmethod
    def _is_nexus_window(handle, process_id):
        """Recognize NEXUS and terminal-host windows displaying its console title."""
        if process_id == os.getpid():
            return True
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            get_console_window = kernel32.GetConsoleWindow
            get_console_window.restype = wintypes.HWND
            console_handle = int(get_console_window() or 0)
            if console_handle and int(handle or 0) == console_handle:
                return True

            # Windows Terminal may own the visible top-level window while
            # conhost owns the actual console HWND. In that case the terminal
            # window shares the console title, even though its PID differs.
            get_console_title = kernel32.GetConsoleTitleW
            get_console_title.argtypes = [wintypes.LPWSTR, wintypes.DWORD]
            get_console_title.restype = wintypes.DWORD
            title_buffer = ctypes.create_unicode_buffer(512)
            title_length = int(get_console_title(title_buffer, len(title_buffer)))
            if not title_length:
                return False
            foreground_title, _ = DesktopControlTool._native_foreground_details(
                handle
            )
            return foreground_title.casefold() == title_buffer.value.strip().casefold()
        except Exception:
            logger.debug("Could not compare foreground title with NEXUS console title.", exc_info=True)
            return False

    def _active_window(self):
        if sys.platform != "win32":
            return None, "Desktop interaction is available only on Windows."

        try:
            foreground_handle = self._foreground_window_handle()
            foreground_title, foreground_pid = (
                self._native_foreground_details(foreground_handle)
                if foreground_handle else ("", None)
            )
        except Exception as error:
            return None, f"I couldn't read the foreground window details: {error}"

        # Commands are submitted through NEXUS itself. When NEXUS owns focus,
        # use the last external application captured by the WinEvent monitor.
        if (
            foreground_handle
            and not self._is_nexus_window(foreground_handle, foreground_pid)
            and not self._is_transient_window(foreground_title)
            and (foreground_title or foreground_pid is None)
        ):
            handle = foreground_handle
            native_title, native_pid = foreground_title, foreground_pid
            with self._window_lock:
                self._last_external_window = {
                    "handle": handle,
                    "title": native_title,
                    "process_id": native_pid,
                }
        else:
            with self._window_lock:
                remembered = dict(self._last_external_window or {})
            if not remembered:
                return None, (
                    "I couldn't identify an external application yet. "
                    "Open the application you want to control, then return to NEXUS."
                )
            handle = remembered["handle"]
            native_title = remembered["title"]
            native_pid = remembered.get("process_id")

        if not handle:
            return None, "Windows did not report a usable application window."

        errors = []
        for backend in ("uia", "win32"):
            try:
                # Desktop has no get_active() method. Resolve the HWND supplied
                # by Windows into a pywinauto wrapper using the selected backend.
                specification = self._desktop(backend).window(handle=handle)
                window = specification.wrapper_object()
                if window and window.is_visible():
                    # Keep the native title/PID: wrapper.window_text() can
                    # return backend-specific identifiers instead of a title.
                    self._last_window_info = {
                        "handle": handle,
                        "title": native_title,
                        "process_id": native_pid,
                    }
                    return window, None
            except Exception as error:
                errors.append(f"{backend}: {error}")

        detail = "; ".join(errors) if errors else "The foreground window could not be inspected."
        return None, f"I couldn't identify the active window. {detail}"

    def _window_title(self, window):
        # Prefer the title read directly from the foreground HWND. pywinauto
        # wrappers can expose backend-specific identifiers as window_text().
        details = getattr(self, "_last_window_info", {})
        native_title = str(details.get("title") or "").strip()
        if native_title:
            return native_title
        try:
            return str(window.window_text() or "").strip()
        except Exception:
            return ""

    def describe_foreground_window(self):
        """Describe the actual Windows foreground window, including NEXUS."""
        if sys.platform != "win32":
            return ToolResponse.failure(
                "Foreground-window inspection is available only on Windows."
            )
        try:
            handle = self._foreground_window_handle()
            if not handle:
                return ToolResponse.failure(
                    "Windows did not report a foreground window."
                )
            title, process_id = self._native_foreground_details(handle)
            if not title:
                return ToolResponse.failure(
                    "The foreground window has no readable title."
                )
            data = {"window_title": title, "process_id": process_id}
            return ToolResponse.success(
                f"The current foreground window is {title}."
                + (f" Its process ID is {process_id}." if process_id else ""),
                data,
            )
        except Exception as error:
            logger.exception("Could not inspect current foreground window")
            return ToolResponse.failure(
                f"I couldn't inspect the current foreground window: {error}"
            )

    def describe_active_window(self):
        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)

        details = getattr(self, "_last_window_info", {})
        title = self._window_title(window)
        process_id = details.get("process_id")
        if not title:
            return ToolResponse.failure(
                "I found the foreground window, but Windows did not provide a readable title."
            )

        data = {"window_title": title}
        if process_id is not None:
            data["process_id"] = process_id

        message = f"The active window is {title}."
        if process_id is not None:
            message += f" Its process ID is {process_id}."
        return ToolResponse.success(message, data)

    def _focus_target_window(self, window, title):
        """Bring the remembered target application to the foreground safely."""
        expected_handle = getattr(self, "_last_window_info", {}).get("handle")
        if not expected_handle:
            return False, "I couldn't verify the target application's window handle."
        try:
            try:
                if window.is_minimized():
                    window.restore()
            except Exception:
                pass
            window.set_focus()
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                if self._foreground_window_handle() == int(expected_handle):
                    return True, None
                time.sleep(0.05)
            actual_handle = self._foreground_window_handle()
            actual_title, actual_pid = (
                self._native_foreground_details(actual_handle)
                if actual_handle else ("", None)
            )
            return False, (
                f"I couldn't bring {title} into focus. The current foreground "
                f"window is {actual_title or 'unknown'}"
                + (f" (PID {actual_pid})" if actual_pid else "")
                + ". I did not send any keystrokes."
            )
        except Exception as error:
            logger.exception("Could not focus target desktop window")
            return False, f"I couldn't focus {title}: {error}"

    @staticmethod
    def _paste_text_via_clipboard(text):
        """Temporarily set Unicode clipboard text and return previous plain text."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        cf_unicode = 13
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.CloseClipboard.restype = wintypes.BOOL
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]

        opened = False
        for _ in range(10):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.03)
        if not opened:
            raise RuntimeError("Windows clipboard is busy; I couldn't prepare the text.")

        previous = None
        try:
            try:
                handle = user32.GetClipboardData(cf_unicode)
                if handle:
                    pointer = kernel32.GlobalLock(handle)
                    if pointer:
                        try:
                            previous = ctypes.wstring_at(pointer)
                        finally:
                            kernel32.GlobalUnlock(handle)
            except Exception:
                previous = None

            if not user32.EmptyClipboard():
                raise RuntimeError("I couldn't prepare the clipboard.")
            payload = (text + "\0").encode("utf-16-le")
            memory = kernel32.GlobalAlloc(0x0002 | 0x0040, len(payload))
            if not memory:
                raise RuntimeError("Windows couldn't allocate clipboard memory.")
            pointer = kernel32.GlobalLock(memory)
            if not pointer:
                kernel32.GlobalFree(memory)
                raise RuntimeError("Windows couldn't lock clipboard memory.")
            try:
                ctypes.memmove(pointer, payload, len(payload))
            finally:
                kernel32.GlobalUnlock(memory)
            if not user32.SetClipboardData(cf_unicode, memory):
                kernel32.GlobalFree(memory)
                raise RuntimeError("Windows rejected the clipboard text.")
        finally:
            user32.CloseClipboard()
        return previous

    @staticmethod
    def _set_clipboard_text(text):
        """Restore previous plain-text clipboard content after the paste."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.CloseClipboard.restype = wintypes.BOOL
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        if not user32.OpenClipboard(None):
            logger.warning("Could not restore the previous text clipboard.")
            return
        try:
            if not user32.EmptyClipboard():
                return
            payload = (text + "\0").encode("utf-16-le")
            memory = kernel32.GlobalAlloc(0x0002 | 0x0040, len(payload))
            if not memory:
                return
            pointer = kernel32.GlobalLock(memory)
            if not pointer:
                kernel32.GlobalFree(memory)
                return
            try:
                ctypes.memmove(pointer, payload, len(payload))
            finally:
                kernel32.GlobalUnlock(memory)
            if not user32.SetClipboardData(13, memory):
                kernel32.GlobalFree(memory)
        finally:
            user32.CloseClipboard()

    def type_text(self, text):
        if not text:
            return ToolResponse.failure("There is no text to type.")
        if len(text) > 5000:
            return ToolResponse.failure(
                "That text is too long for one typing action. Please split it into smaller sections."
            )

        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)

        title = self._window_title(window) or "the active window"
        focused, focus_error = self._focus_target_window(window, title)
        if not focused:
            return ToolResponse.failure(focus_error)
        try:
            from pywinauto.keyboard import send_keys

            # Clipboard paste avoids dropped/reordered synthetic key events.
            previous_clipboard_text = self._paste_text_via_clipboard(text)
            send_keys("^v")
            time.sleep(0.2)
            if previous_clipboard_text is not None:
                self._set_clipboard_text(previous_clipboard_text)

            # The target HWND was verified as foreground immediately before
            # sending. Re-querying the remembered active window here can
            # produce a false failure if Windows changes focus during normal
            # input processing, even when the text was delivered correctly.
            return ToolResponse.success(
                f"I sent the text to {title}. Please check the field to confirm it appeared correctly.",
                {"window_title": title, "characters_sent": len(text), "verified": False},
            )
        except Exception as error:
            logger.exception("Could not type into active window")
            return ToolResponse.failure(f"I couldn't type into {title}: {error}")

    def select_text(self, target):
        """Select the first exact occurrence of text using UI Automation TextPattern."""
        if not target:
            return ToolResponse.failure("Tell me which word or phrase to select.")

        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)

        title = self._window_title(window) or "the active window"
        focused, focus_error = self._focus_target_window(window, title)
        if not focused:
            return ToolResponse.failure(focus_error)

        # Prefer editable/document controls that expose the UIA TextPattern.
        # Use the underlying range directly so custom edit wrappers are supported.
        candidates = []
        pattern_available = False
        try:
            controls = window.descendants()
        except Exception as error:
            return ToolResponse.failure(
                f"I couldn't inspect selectable text in {title}: {error}"
            )

        priority = {"Edit": 0, "Document": 1, "Pane": 2, "Custom": 3}
        for control in controls:
            try:
                if not control.is_visible() or not control.is_enabled():
                    continue
                control_type = str(control.element_info.control_type or "")
                if control_type not in priority:
                    continue

                text_pattern = control.iface_text
                document_range = text_pattern.DocumentRange
                pattern_available = True
                document_text = document_range.GetText(-1) or ""
                if target not in document_text:
                    continue

                occurrence_count = document_text.count(target)
                candidates.append((
                    priority[control_type],
                    control,
                    document_range,
                    occurrence_count,
                ))
            except Exception:
                # Most controls in a window do not support TextPattern. Keep
                # scanning; only a matching text range is a viable candidate.
                continue

        if not candidates:
            if not pattern_available:
                return ToolResponse.failure(
                    f"{title} does not expose a Windows UI Automation text range "
                    "that NEXUS can use for exact text selection."
                )
            return ToolResponse.failure(
                f"I couldn't find the exact text '{target}' in {title}. "
                "Check its spelling and capitalization."
            )

        best_priority = min(item[0] for item in candidates)
        best_candidates = [item for item in candidates if item[0] == best_priority]
        if len(best_candidates) != 1:
            return ToolResponse.failure(
                f"I found the requested text in {len(best_candidates)} equally suitable "
                f"controls in {title}. I didn't select anything because the target "
                "control is ambiguous."
            )

        _, _control, document_range, occurrence_count = best_candidates[0]
        try:
            selection_range = document_range.FindText(target, False, False)
            if selection_range is None:
                return ToolResponse.failure(
                    f"I couldn't create a selectable text range for '{target}' in {title}."
                )
            selection_range.Select()
        except Exception as error:
            logger.exception("UI Automation text selection failed")
            return ToolResponse.failure(
                f"I found '{target}' in {title}, but Windows couldn't select its text range: {error}"
            )

        message = f"I selected '{target}' in {title}."
        if occurrence_count > 1:
            message += (
                f" It appears {occurrence_count} times, so I selected the first occurrence."
            )
        return ToolResponse.success(
            message,
            {
                "window_title": title,
                "selected_text": target,
                "occurrence_count": occurrence_count,
                "occurrence_index": 1,
                "verified": True,
                "method": "uia_text_pattern",
            },
        )

    def select_paragraph(self, paragraph_index):
        """Select a numbered paragraph, where blank lines delimit paragraphs."""
        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)

        title = self._window_title(window) or "the active window"
        focused, focus_error = self._focus_target_window(window, title)
        if not focused:
            return ToolResponse.failure(focus_error)

        candidates = []
        pattern_available = False
        try:
            controls = window.descendants()
        except Exception as error:
            return ToolResponse.failure(
                f"I couldn't inspect paragraphs in {title}: {error}"
            )

        priority = {"Edit": 0, "Document": 1, "Pane": 2, "Custom": 3}
        for control in controls:
            try:
                if not control.is_visible() or not control.is_enabled():
                    continue
                control_type = str(control.element_info.control_type or "")
                if control_type not in priority:
                    continue
                document_range = control.iface_text.DocumentRange
                pattern_available = True
                document_text = document_range.GetText(-1) or ""
                paragraphs = []
                for paragraph_match in re.finditer(
                    r"(?P<paragraph>.*?)(?:\r?\n[ \t]*\r?\n|\Z)",
                    document_text,
                    re.DOTALL,
                ):
                    raw_paragraph = paragraph_match.group("paragraph")
                    leading = len(raw_paragraph) - len(raw_paragraph.lstrip())
                    trailing = len(raw_paragraph.rstrip())
                    if trailing <= leading:
                        continue
                    start_offset = paragraph_match.start("paragraph") + leading
                    end_offset = paragraph_match.start("paragraph") + trailing
                    paragraphs.append((
                        document_text[start_offset:end_offset],
                        start_offset,
                        end_offset,
                    ))
                if not paragraphs:
                    continue
                index = paragraph_index if paragraph_index >= 0 else len(paragraphs) - 1
                if index >= len(paragraphs):
                    continue
                paragraph_text, start_offset, end_offset = paragraphs[index]
                candidates.append((
                    priority[control_type], control, document_range,
                    paragraph_text, len(paragraphs), index,
                    start_offset, end_offset, len(document_text),
                ))
            except Exception:
                continue

        if not candidates:
            if not pattern_available:
                return ToolResponse.failure(
                    f"{title} does not expose a Windows UI Automation text range "
                    "that NEXUS can use for paragraph selection."
                )
            return ToolResponse.failure(
                f"I couldn't find that paragraph in {title}. Check that the document "
                "contains the requested paragraph and that paragraphs are separated "
                "by blank lines."
            )

        best_priority = min(item[0] for item in candidates)
        best = [item for item in candidates if item[0] == best_priority]
        if len(best) != 1:
            return ToolResponse.failure(
                f"I found paragraph text in {len(best)} equally suitable controls "
                f"in {title}. I didn't select anything because the target is ambiguous."
            )

        (
            _, _control, document_range, paragraph_text, count, index,
            start_offset, end_offset, document_length,
        ) = best[0]
        try:
            # FindText() can return an unexpectedly broad range in some
            # Windows text providers. Build the exact range by character
            # offsets from a clone of the document range instead.
            selection_range = document_range.Clone()
            selection_range.MoveEndpointByUnit(1, 0, -document_length)
            selection_range.MoveEndpointByUnit(0, 0, start_offset)
            selection_range.MoveEndpointByUnit(1, 0, end_offset)
            selected_text = selection_range.GetText(-1) or ""
            if selected_text != paragraph_text:
                return ToolResponse.failure(
                    f"I located paragraph {index + 1} in {title}, but Windows "
                    "didn't produce the exact paragraph range. I left the text unchanged."
                )
            selection_range.Select()
        except Exception as error:
            logger.exception("UI Automation paragraph selection failed")
            return ToolResponse.failure(
                f"I found the paragraph in {title}, but Windows couldn't select it: {error}"
            )

        return ToolResponse.success(
            f"I selected paragraph {index + 1} of {count} in {title}.",
            {
                "window_title": title,
                "selected_text": paragraph_text,
                "paragraph_index": index + 1,
                "paragraph_count": count,
                "verified": True,
                "method": "uia_text_pattern",
            },
        )

    @staticmethod
    def _clipboard_sequence_number():
        """Return Windows' clipboard change counter."""
        import ctypes

        get_sequence = ctypes.windll.user32.GetClipboardSequenceNumber
        get_sequence.restype = ctypes.c_uint
        return int(get_sequence())

    @staticmethod
    def _read_clipboard_text():
        """Read Unicode text currently available on the Windows clipboard."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.CloseClipboard.restype = wintypes.BOOL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]

        opened = False
        for _ in range(10):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.03)
        if not opened:
            return None
        try:
            handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
            if not handle:
                return None
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                return None
            try:
                return ctypes.wstring_at(pointer)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    def _verify_copy_to_clipboard(self, previous_sequence):
        """Wait for Ctrl+C to update the clipboard with readable text."""
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            try:
                current_sequence = self._clipboard_sequence_number()
                if current_sequence != previous_sequence:
                    copied_text = self._read_clipboard_text()
                    if copied_text:
                        return copied_text
            except Exception:
                logger.debug("Clipboard copy verification attempt failed.", exc_info=True)
            time.sleep(0.05)
        return None

    def send_shortcut(self, keys, action_name):
        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)

        title = self._window_title(window) or "the active window"
        focused, focus_error = self._focus_target_window(window, title)
        if not focused:
            return ToolResponse.failure(focus_error)
        try:
            from pywinauto.keyboard import send_keys

            if keys in ("^c", "^a^c"):
                # Copy-all selects the document before issuing Ctrl+C.
                if keys == "^a^c":
                    send_keys("^a")
                    time.sleep(0.05)
                # A successful send_keys call only proves that the shortcut
                # was emitted. Verify that Windows actually received copied
                # text before reporting success to the user.
                previous_sequence = self._clipboard_sequence_number()
                send_keys("^c")
                copied_text = self._verify_copy_to_clipboard(previous_sequence)
                if copied_text is None:
                    return ToolResponse.failure(
                        f"I sent the copy shortcut to {title}, but I couldn't verify "
                        "that any text reached the clipboard. Make sure text is "
                        "selected in the target application and try again."
                    )
                return ToolResponse.success(
                    f"I copied {len(copied_text)} characters from {title} to the clipboard.",
                    {
                        "window_title": title,
                        "shortcut": action_name,
                        "verified": True,
                        "copied_characters": len(copied_text),
                    },
                )

            if keys in ("^x", "^a^x"):
                # Cut-all must select the document before issuing Ctrl+X.
                if keys == "^a^x":
                    send_keys("^a")
                    time.sleep(0.05)
                previous_sequence = self._clipboard_sequence_number()
                send_keys("^x")
                cut_text = self._verify_copy_to_clipboard(previous_sequence)
                if cut_text is None:
                    return ToolResponse.failure(
                        f"I sent the cut shortcut to {title}, but couldn't verify "
                        "that the selected text reached the clipboard. Make sure "
                        "the target contains selectable text and try again."
                    )
                return ToolResponse.success(
                    f"I cut {len(cut_text)} characters from {title} to the clipboard.",
                    {
                        "window_title": title,
                        "shortcut": action_name,
                        "verified": True,
                        "cut_characters": len(cut_text),
                    },
                )

            send_keys(keys)
            time.sleep(0.15)
            # Some valid shortcuts (for example Ctrl+O and Save As) are
            # expected to open a dialog and change the active window.
            return ToolResponse.success(
                f"I sent {action_name} to {title}.",
                {"window_title": title, "shortcut": action_name, "verified": False},
            )
        except Exception as error:
            logger.exception("Could not send keyboard shortcut")
            return ToolResponse.failure(f"I couldn't perform {action_name}: {error}")

    @staticmethod
    def _normalize_control_name(value):
        """Normalize a spoken control label without changing its meaning."""
        value = re.sub(r"\s+", " ", str(value or "").strip()).casefold()
        value = re.sub(r"^the\s+", "", value)
        value = re.sub(
            r"\s+(?:button|menu item|menu|tab|checkbox|check box|radio button)$",
            "",
            value,
        )
        # UI Automation names may expose access-key markers or trailing
        # ellipses that are not normally spoken by the user.
        value = value.replace("&", "").replace("...", "").replace("…", "")
        return value.strip()

    @staticmethod
    def _read_control_name(control):
        """Read the accessible label exposed by the UI Automation provider."""
        candidates = []
        try:
            candidates.append(control.window_text())
        except Exception:
            pass
        try:
            candidates.append(control.element_info.name)
        except Exception:
            pass
        for candidate in candidates:
            if str(candidate or "").strip():
                return str(candidate).strip()
        return ""

    def click_control(self, requested_name):
        requested_name = requested_name.strip()
        normalized_request = self._normalize_control_name(requested_name)
        if not normalized_request:
            return ToolResponse.failure("Tell me which visible control to click.")

        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)

        title = self._window_title(window) or "the active window"
        try:
            matches = []
            for control in window.descendants():
                try:
                    control_name = self._read_control_name(control)
                    control_type = str(control.element_info.control_type or "")
                    if (
                        self._normalize_control_name(control_name) == normalized_request
                        and control_type in self.CLICKABLE_TYPES
                        and control.is_visible()
                        and control.is_enabled()
                    ):
                        matches.append(control)
                except Exception:
                    continue

            if not matches:
                return ToolResponse.failure(
                    f"I couldn't find an enabled visible control named "
                    f"'{normalized_request}' in {title}."
                )
            if len(matches) > 1:
                return ToolResponse.failure(
                    f"I found {len(matches)} controls named '{normalized_request}' in {title}. "
                    "Please make the target more specific."
                )

            label = normalized_request
            requires_confirmation = (
                label in self.SENSITIVE_LABELS
                or any(
                    label.startswith(sensitive + " ")
                    for sensitive in self.SENSITIVE_LABELS
                )
            )
            if requires_confirmation:
                self._pending_confirmation = (normalized_request, title)
                return ToolResponse.failure(
                    f"Clicking '{normalized_request}' may have an external or destructive effect. "
                    "Please review the active window, then say 'confirm' if you want me to click it."
                )

            focused, focus_error = self._focus_target_window(window, title)
            if not focused:
                return ToolResponse.failure(focus_error)
            matches[0].click_input()
            time.sleep(0.15)
            return ToolResponse.success(
                f"I clicked '{normalized_request}' in {title}. "
                "Please check the application to confirm the expected result.",
                {"window_title": title, "control": normalized_request, "verified": False},
            )
        except Exception as error:
            logger.exception("Could not click desktop control")
            return ToolResponse.failure(f"I couldn't click '{normalized_request}': {error}")

    def confirm_pending_click(self):
        pending = self._pending_confirmation
        if not pending:
            return ToolResponse.failure("There is no desktop action waiting for confirmation.")

        requested_name, original_title = pending
        self._pending_confirmation = None

        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)

        if self._window_title(window) != original_title:
            return ToolResponse.failure(
                "The active window changed, so I cancelled the pending click. "
                "Please issue the request again in the correct window."
            )

        try:
            matches = []
            for control in window.descendants():
                try:
                    if (
                        str(control.window_text() or "").strip().casefold()
                        == requested_name.casefold()
                        and str(control.element_info.control_type or "") in self.CLICKABLE_TYPES
                        and control.is_visible()
                        and control.is_enabled()
                    ):
                        matches.append(control)
                except Exception:
                    continue

            if len(matches) != 1:
                return ToolResponse.failure(
                    "I couldn't safely identify the same unique control, so I cancelled the click."
                )

            matches[0].click_input()
            time.sleep(0.15)
            return ToolResponse.success(
                f"Confirmed: I clicked '{requested_name}' in {original_title}. "
                "Please check the application to confirm the result.",
                {"window_title": original_title, "control": requested_name, "confirmed": True, "verified": False},
            )
        except Exception as error:
            logger.exception("Confirmed desktop click failed")
            return ToolResponse.failure(f"I couldn't complete the confirmed click: {error}")
