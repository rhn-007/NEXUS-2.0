"""
NEXUS desktop interaction.

Uses Windows UI Automation through pywinauto, with its Win32 backend as a
fallback. Actions are deliberately constrained to explicit, understandable commands.
Hand pointer input uses bounded normalized coordinates and UI Automation checks;
arbitrary shell commands and unvalidated screen coordinates are never accepted.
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


# Load pywin32 and pywinauto dependencies from the dedicated D: drive.
_PYTHON_PACKAGES = r"D:\\NEXUS_MODELS\\hand_control\\packages"
_PYWIN32_DLLS = os.path.join(_PYTHON_PACKAGES, "pywin32_system32")
_PYWIN32_DLL_HANDLE = None


def _configure_pywinauto_paths():
    """Make the external D: pywinauto installation available to NEXUS."""
    global _PYWIN32_DLL_HANDLE

    if sys.platform != "win32":
        return

    paths = [
        _PYTHON_PACKAGES,
        os.path.join(_PYTHON_PACKAGES, "win32"),
        os.path.join(_PYTHON_PACKAGES, "win32", "lib"),
        os.path.join(_PYTHON_PACKAGES, "pythonwin"),
    ]
    sys.path[:0] = [
        path for path in paths
        if os.path.isdir(path) and path not in sys.path
    ]

    # Keep the DLL directory handle alive for the process lifetime.
    if (
        _PYWIN32_DLL_HANDLE is None
        and os.path.isdir(_PYWIN32_DLLS)
        and hasattr(os, "add_dll_directory")
    ):
        _PYWIN32_DLL_HANDLE = os.add_dll_directory(_PYWIN32_DLLS)


_configure_pywinauto_paths()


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
        "delete selected text": "{DELETE}",
        "delete selection": "{DELETE}",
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
    MOUSE_TARGET_TYPES = CLICKABLE_TYPES | {
        "ListItem", "TreeItem", "DataItem", "Text", "Edit", "Document",
        # Many browser canvases and custom app surfaces expose only generic
        # UIA containers even though they accept ordinary pointer input.
        "Pane", "Group", "Custom",
    }
    EDITABLE_SURFACE_TYPES = {"Edit", "Document"}
    EDITABLE_SURFACE_ALIASES = {
        "text area", "text editor", "editing area", "editor",
        "document area", "document", "document text",
        "document body", "main document body", "main editing area",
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

    @staticmethod
    def _is_new_document_command(query):
        text = DesktopControlTool._clean(query)
        return bool(re.fullmatch(
            r"^(?:please\s+)?(?:(?:create|make|start|open)\s+"
            r"(?:(?:a|the)\s+)?(?:new\s+)?(?:blank\s+)?document|"
            r"new\s+(?:blank\s+)?document)$",
            text,
        ))

    def create_new_document(self):
        """Create a document from Word's start screen or an open document."""
        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)
        title = self._window_title(window) or "the active window"
        if "word" not in title.casefold():
            return ToolResponse.failure(
                f"The active application is {title}, not Microsoft Word. "
                "I did not send a new-document command."
            )

        shortcut_result = self.send_shortcut("^n", "new document")
        if not getattr(shortcut_result, "success", False):
            return shortcut_result

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                current_window, current_error = self._active_window()
                if current_error:
                    current_window = window
                matches = []
                for control in current_window.descendants():
                    try:
                        name = self._normalize_control_name(self._read_control_name(control))
                        if (
                            name == "blank document"
                            and control.is_visible()
                            and control.is_enabled()
                            and callable(getattr(control, "click_input", None))
                        ):
                            matches.append(control)
                    except Exception:
                        continue
                if len(matches) == 1:
                    matches[0].click_input()
                    time.sleep(0.25)
                    return ToolResponse.success(
                        "I selected Blank document from Word's New screen.",
                        {"window_title": title, "action": "select_blank_document", "verified": False},
                    )
                if len(matches) > 1:
                    return ToolResponse.failure("Word displayed more than one Blank document control. I did not choose one because the target is ambiguous.")
                current_title = self._window_title(current_window) or ""
                if current_title.casefold() != title.casefold() and "word" in current_title.casefold() and "document" in current_title.casefold():
                    return ToolResponse.success(
                        f"Word opened a new document: {current_title}.",
                        {"window_title": current_title, "action": "new_document", "verified": True},
                    )
            except Exception:
                logger.debug("Waiting for Word's new-document screen.", exc_info=True)
            time.sleep(0.1)
        return ToolResponse.failure("I sent Ctrl+N to Word, but couldn't identify the Blank document control on its New screen or verify that a new document opened. I did not guess at another control.")
    @classmethod
    def _normalize_mouse_target(cls, target):
        """Normalize conversational location phrases into stable target aliases."""
        value = re.sub(r"\s+", " ", str(target or "").strip()).casefold()
        value = re.sub(r"^(?:(?:in|inside|within|on|over|at)\s+)+", "", value)
        value = re.sub(r"^(?:(?:the|this|that)\s+)+", "", value)
        value = re.sub(r"[.!?]+$", "", value).strip()
        aliases = {
            "main document": "main document body",
            "document": "document body",
            "document content": "main document body",
            "document canvas": "main document body",
            "page content": "main document body",
            "main editing surface": "main document body",
            "main editor": "main document body",
            "text editing area": "text area",
        }
        return aliases.get(value, value)

    @classmethod
    def _mouse_action_request(cls, query):
        """Parse named mouse actions without accepting arbitrary coordinates."""
        raw = re.sub(r"\s+", " ", str(query or "").strip()).rstrip(" .!?")
        click_patterns = (
            (r"(?:please\s+)?right[- ]click(?:\s+(?:on|in|inside|within|at))?\s+(.+)", "right_click"),
            (r"(?:please\s+)?double[- ]click(?:\s+(?:on|in|inside|within|at))?\s+(.+)", "double_click"),
        )
        for pattern, action in click_patterns:
            match = re.fullmatch(pattern, raw, re.IGNORECASE)
            if match:
                target = re.sub(
                    r"^(?:(?:in|inside|within|on|over|at)\s+)+", "",
                    match.group(1).strip(), flags=re.IGNORECASE,
                )
                return {"action": action, "target": target} if target else None

        match = re.fullmatch(
            r"(?:please\s+)?scroll\s+(up|down)"
            r"(?:\s+(?:in|over|on|inside|within|at)\s+(.+?))?"
            r"(?:\s+by\s+(\d+)(?:\s+(?:notches|ticks|steps))?)?",
            raw, re.IGNORECASE,
        )
        if match:
            amount = int(match.group(3) or 3)
            if not 1 <= amount <= 20:
                return None
            target = re.sub(
                r"^(?:(?:in|inside|within|on|over|at)\s+)+", "",
                match.group(2).strip(), flags=re.IGNORECASE,
            ) if match.group(2) else None
            return {
                "action": "scroll",
                "direction": match.group(1).casefold(),
                "target": target or None,
                "amount": amount,
            }
        return None

    def can_handle(self, query):
        if sys.platform != "win32" or not query:
            return False

        text = self._clean(query)
        if (
            text in self.ACTIVE_QUERIES
            or text in self.FOREGROUND_QUERIES
            or self._shortcut_for(text) is not None
            or self._is_new_document_command(text)
            or self._mouse_action_request(query) is not None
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
        if self._text_insertion_payload(query) is not None:
            return True
        if self._current_word_deletion(query) or self._current_line_deletion(query):
            return True
        if self._deletion_target(query) is not None:
            return True
        if re.match(
            r"""^(?:please\s+)?replace\s+(?:the\s+)?(?:text|phrase|word)\s+(["']).+?\1\s+with\s+.+$""",
            str(query or "").strip(), re.IGNORECASE | re.DOTALL,
        ):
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
        direct_open = re.match(r"^(?:please\s+)?open\s+(.+)$", raw, re.IGNORECASE)
        if direct_open and self._looks_like_document_path(direct_open.group(1)):
            return True
        direct_save = re.match(r"^(?:please\s+)?save\s+as\s+(.+)$", raw, re.IGNORECASE)
        if direct_save and self._looks_like_document_path(direct_save.group(1)):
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

    @staticmethod
    def _text_insertion_payload(query):
        """Extract text from explicit type/insert commands without losing formatting."""
        raw = str(query or "").strip()
        patterns = (
            # Composite editing instructions retain the line break in the payload.
            (r"^(?:please\s+)?(?:insert|start|begin)\s+(?:a\s+)?new\s+line\s+"
             r"(?:and\s+)?(?:type|write|enter|insert)\s+(.+)$", "\r\n"),
            (r"^(?:please\s+)?(?:add|write|type|insert)\s+(.+?)\s+"
             r"(?:on|onto)\s+(?:the\s+)?next\s+line$", "\r\n"),
            r"^(?:please\s+)?type\s+(.+)$",
            r"^(?:please\s+)?(?:enter|insert)\s+(?:(?:the|this|following)\s+){0,2}"
            r"(?:text|content)\s*(?:[:\-–—]\s*|\s+)(.+)$",
            r"^(?:please\s+)?(?:enter|insert)\s*[:\-–—]\s*(.+)$",
        )
        for item in patterns:
            pattern, prefix = item if isinstance(item, tuple) else (item, "")
            match = re.match(pattern, raw, re.IGNORECASE | re.DOTALL)
            if match:
                payload = match.group(1).strip()
                return (prefix + payload) if payload else None


    @staticmethod
    def _current_line_deletion(query):
        """Recognize requests to delete the line containing the caret."""
        text = re.sub(r"\s+", " ", str(query or "").strip().lower()).strip(" .!?")
        return bool(re.fullmatch(
            r"(?:please )?(?:delete|remove) "
            r"(?:(?:the )?current line|(?:the )?line (?:at|under) (?:the )?cursor)",
            text,
        ))

    @staticmethod
    def _current_word_deletion(query):
        """Recognize requests to delete the word at the insertion cursor."""
        text = re.sub(r"\s+", " ", str(query or "").strip().lower()).strip(" .!?")
        return bool(re.fullmatch(
            r"(?:please )?(?:delete|remove) "
            r"(?:(?:the )?current word|(?:the )?word under (?:the )?cursor|"
            r"(?:the )?word at (?:the )?cursor)",
            text,
        ))

    @staticmethod
    def _deletion_target(query):
        """Extract an explicitly named word, phrase, or text span to delete."""
        raw = str(query or "").strip()
        match = re.match(
            r"^(?:please\s+)?(?:delete|remove)\s+(?:(?:the|this)\s+)?"
            r"(?:word|phrase|text)\s*(?:[:\-–—]\s*|\s+)?"
            r"(?:(?:called|named)\s+)?(.+?)\s*[.!?]*$",
            raw,
            re.IGNORECASE | re.DOTALL,
        )
        if not match:
            return None
        target = match.group(1).strip()
        if len(target) >= 2 and target[0] == target[-1] and target[0] in ('"', "'"):
            target = target[1:-1]
        return target or None

    @classmethod
    def _paragraph_selection_index(cls, query):
        return DesktopWorkflowMixin._paragraph_selection_index(query)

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
            (r"^paste(?:\s+(?:(?:the|my)\s+)?(?:(?:copied|clipboard)\s+)?(?:text|content|contents))?$", "^v"),
            (r"^paste\s+(?:what\s+i\s+copied|from\s+the\s+clipboard)$", "^v"),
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

            mouse_request = self._mouse_action_request(query)
            if mouse_request:
                return self.perform_mouse_action(**mouse_request)

            if self._is_new_document_command(text):
                return self.create_new_document()

            shortcut = self._shortcut_for(text)
            if shortcut:
                if shortcut == "^+s":
                    window, error = self._active_window()
                    if error:
                        return ToolResponse.failure(error)
                    title = self._window_title(window) or ""
                    if "word" in title.casefold():
                        shortcut = "{F12}"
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

            direct_open = re.match(
                r"^(?:please\s+)?open\s+(.+)$", raw, re.IGNORECASE
            )
            if direct_open and self._looks_like_document_path(direct_open.group(1)):
                return self.open_document(direct_open.group(1).strip().strip('"'))

            save_as_match = re.match(
                r"^(?:please\s+)?save\s+(?:the\s+)?(?:document|file)\s+as\s+(.+?)\s*$",
                raw, re.IGNORECASE | re.DOTALL,
            )
            if save_as_match:
                return self.save_document_as(save_as_match.group(1).strip().strip('"'))

            direct_save = re.match(
                r"^(?:please\s+)?save\s+as\s+(.+)$", raw, re.IGNORECASE
            )
            if direct_save and self._looks_like_document_path(direct_save.group(1)):
                return self.save_document_as(direct_save.group(1).strip().strip('"'))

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
                target = re.sub(
                    r"^(?:the\s+)?(?:window|application)\s+", "", target,
                    flags=re.IGNORECASE,
                )
                target = re.sub(
                    r"^(?:the\s+)?|\s+(?:window|application)$", "", target,
                    flags=re.IGNORECASE,
                ).strip()
                return self.switch_to_window(target)

            if self._current_word_deletion(query):
                return self.delete_current_word()

            if self._current_line_deletion(query):
                return self.delete_current_line()

            deletion_target = self._deletion_target(query)
            if deletion_target:
                selection = self.select_text(deletion_target)
                if not getattr(selection, "success", False):
                    return selection
                return self.send_shortcut("{DELETE}", f"delete {deletion_target}")

            selection_target = self._selection_target(query)
            if selection_target:
                return self.select_text(selection_target)

            # Replace an exact quoted phrase, word or text span.
            raw = str(query).strip()
            exact_replacement = re.match(
                r"""^(?:please\s+)?replace\s+(?:the\s+)?(?:text|phrase|word)\s+(["'])(.+?)\1\s+with\s+(.+)$""",
                raw, re.IGNORECASE | re.DOTALL,
            )
            if exact_replacement:
                return self.replace_text(
                    exact_replacement.group(2), exact_replacement.group(3).strip()
                )

            # Preserve the replacement payload's original casing and punctuation.
            raw = str(query).strip()
            replacement = re.match(
                r"^(?:please\s+)?replace\s+(?:the\s+)?"
                r"(?:selected|highlighted)\s+(?:text|content|selection)\s+with\s+(.+)$",
                raw,
                re.IGNORECASE | re.DOTALL,
            )
            if replacement:
                return self.type_text(replacement.group(1).strip())

            payload = self._text_insertion_payload(query)
            if payload is not None:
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
        return DesktopWorkflowMixin.select_text(self, target)

    def select_paragraph(self, paragraph_index):
        return DesktopWorkflowMixin.select_paragraph(self, paragraph_index)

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

    def delete_current_line(self):
        """Delete the text on the caret's current line after verifying selection."""
        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)

        title = self._window_title(window) or "the active window"
        focused, focus_error = self._focus_target_window(window, title)
        if not focused:
            return ToolResponse.failure(focus_error)

        candidate, _document_text, failure = self._text_control(window, title)
        if failure:
            return failure

        try:
            from pywinauto.keyboard import send_keys

            _priority, _control, text_pattern, _document_range, _text = candidate
            # Select from the start to the end of the current line. The UIA
            # selection is read back before any destructive key is sent.
            send_keys("{HOME}")
            send_keys("+{END}")
            time.sleep(0.1)
            selected = self._selected_texts(text_pattern)
            selected_text = selected[0] if len(selected) == 1 else ""
            if not selected_text or "\r" in selected_text or "\n" in selected_text:
                send_keys("{RIGHT}")
                return ToolResponse.failure(
                    f"I couldn't verify the current line in {title}; "
                    "I left the document unchanged."
                )

            send_keys("{DELETE}")
            # At the start of the now-empty line, remove its line break when
            # one exists. At the final line there is no following character.
            send_keys("{DELETE}")
            return ToolResponse.success(
                f"I deleted the current line in {title}.",
                {"window_title": title, "deleted_text": selected_text, "verified": True},
            )
        except Exception as error:
            logger.exception("Could not delete the current line")
            return ToolResponse.failure(
                f"I couldn't safely delete the current line in {title}: {error}"
            )

    def delete_current_word(self):
        """Delete the single word selected relative to the current caret."""
        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)

        title = self._window_title(window) or "the active window"
        focused, focus_error = self._focus_target_window(window, title)
        if not focused:
            return ToolResponse.failure(focus_error)

        candidate, _document_text, failure = self._text_control(window, title)
        if failure:
            return failure

        try:
            from pywinauto.keyboard import send_keys

            # Ctrl+Left moves to the beginning of the word containing (or
            # immediately preceding) the caret. Ctrl+Shift+Right selects it.
            send_keys("^{LEFT}")
            send_keys("^+{RIGHT}")
            time.sleep(0.1)

            _priority, _control, text_pattern, _document_range, _text = candidate
            selected = self._selected_texts(text_pattern)
            selected_text = selected[0] if len(selected) == 1 else ""
            word = selected_text.strip()
            if (
                not word
                or not re.fullmatch(r"[\w]+(?:['’\-][\w]+)*", word, re.UNICODE)
            ):
                send_keys("{RIGHT}")
                return ToolResponse.failure(
                    f"I couldn't verify a single current word in {title}; "
                    "I left the document unchanged."
                )

            send_keys("{DELETE}")
            return ToolResponse.success(
                f"I deleted the current word '{word}' in {title}.",
                {"window_title": title, "deleted_text": word, "verified": True},
            )
        except Exception as error:
            logger.exception("Could not delete the current word")
            return ToolResponse.failure(
                f"I couldn't safely delete the current word in {title}: {error}"
            )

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

    @staticmethod
    def _control_center(control):
        """Return the center of an accessible control's bounding rectangle."""
        rectangle = control.rectangle()
        return (
            int((rectangle.left + rectangle.right) / 2),
            int((rectangle.top + rectangle.bottom) / 2),
        )

    @staticmethod
    def _vertical_scroll_percent(control):
        """Read UIA ScrollPattern state when the provider exposes it."""
        try:
            value = float(control.iface_scroll.VerticalScrollPercent)
            return value if value >= 0 else None
        except Exception:
            return None

    def _visible_ui_snapshot(self, window):
        """Capture visible UI labels/types for before-and-after action checks."""
        controls = []
        try:
            for control in window.descendants():
                try:
                    if control.is_visible():
                        controls.append((
                            self._normalize_control_name(self._read_control_name(control)),
                            str(control.element_info.control_type or ""),
                        ))
                except Exception:
                    continue
        except Exception:
            pass
        return (self._window_title(window), tuple(controls))

    @staticmethod
    def _screen_dimensions():
        """Return the primary display dimensions in physical pixels."""
        import ctypes

        user32 = ctypes.windll.user32
        return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))

    @classmethod
    def _normalized_screen_point(cls, x, y):
        """Convert validated normalized camera coordinates to screen pixels."""
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            return None
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            return None
        width, height = cls._screen_dimensions()
        if width <= 1 or height <= 1:
            return None
        # Mirror the horizontal camera axis so hand motion matches the user's view.
        return round((1.0 - x) * (width - 1)), round(y * (height - 1))

    def move_pointer_normalized(self, x, y):
        """Move the pointer from normalized camera coordinates."""
        if sys.platform != "win32":
            return ToolResponse.failure("Hand pointer control is available only on Windows.")
        point = self._normalized_screen_point(x, y)
        if point is None:
            return ToolResponse.failure("The hand pointer position is invalid or outside the screen.")
        try:
            from pywinauto import mouse

            mouse.move(coords=point)
            return ToolResponse.success(
                "Moved the pointer using the right index fingertip.",
                {"action": "move_pointer", "position": point, "verified": False},
            )
        except Exception as error:
            logger.exception("Hand pointer movement failed")
            return ToolResponse.failure(f"I couldn't move the hand pointer: {error}")

    def click_pointer_normalized(self, x, y):
        """Click a safe, accessible UIA target anywhere on the Windows desktop.

        The target is resolved at the actual screen coordinate, not relative to
        the previously active application. This allows hand clicks on other
        applications, the taskbar, and desktop icons while retaining the
        accessible-control allowlist and sensitive-action block.
        """
        if sys.platform != "win32":
            return ToolResponse.failure("Hand pointer control is available only on Windows.")
        point = self._normalized_screen_point(x, y)
        if point is None:
            return ToolResponse.failure("The hand click position is invalid or outside the screen.")

        try:
            control = self._desktop("uia").from_point(*point)
            if not control.is_visible() or not control.is_enabled():
                return ToolResponse.failure(
                    "The control under the pointer is not visible and enabled; I did not click."
                )

            control_type = str(getattr(control.element_info, "control_type", "") or "")
            if control_type not in self.MOUSE_TARGET_TYPES:
                return ToolResponse.failure(
                    f"The pointer is over an unsupported {control_type or 'unknown'} control; I did not click."
                )

            label = self._normalize_control_name(self._read_control_name(control))
            if label in self.SENSITIVE_LABELS or any(
                label.startswith(item + " ") for item in self.SENSITIVE_LABELS
            ):
                return ToolResponse.failure(
                    f"The control '{label}' may perform a sensitive action. "
                    "Gesture clicking is blocked; use NEXUS's confirmation-protected workflow."
                )

            # Resolve the actual owning window for diagnostics only. Do not
            # force focus to the old foreground window: the coordinate click
            # naturally activates whichever permitted target is underneath it.
            title = "the Windows desktop"
            try:
                parent = control.top_level_parent()
                parent_title = self._window_title(parent)
                if parent_title:
                    title = parent_title
            except Exception:
                pass

            from pywinauto import mouse
            mouse.click(button="left", coords=point)
            return ToolResponse.success(
                f"Clicked the accessible control '{label or control_type}' in {title}. "
                "Please check the application to confirm the result.",
                {
                    "window_title": title,
                    "control": label,
                    "control_type": control_type,
                    "action": "left_click",
                    "position": point,
                    "verified": False,
                    "interaction_dispatched": True,
                },
            )
        except Exception as error:
            logger.exception("Hand pointer click failed")
            return ToolResponse.failure(f"I couldn't safely click at the hand pointer: {error}")

    def perform_mouse_action(self, action, target=None, direction=None, amount=3):
        """Perform a named, focus-checked mouse action in the active application."""
        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)
        title = self._window_title(window) or "the active window"

        try:
            target_control = None
            if target:
                normalized = self._normalize_control_name(
                    self._normalize_mouse_target(target)
                )
                matches = []
                descendants = window.descendants()
                for control in descendants:
                    try:
                        if (
                            self._normalize_control_name(self._read_control_name(control)) == normalized
                            and control.is_visible()
                            and control.is_enabled()
                        ):
                            kind = str(control.element_info.control_type or "")
                            if action == "scroll" or kind in self.MOUSE_TARGET_TYPES:
                                matches.append(control)
                    except Exception:
                        continue

                # Generic descriptions refer to editable surfaces, not
                # necessarily controls literally named by the user.
                if not matches and normalized in self.EDITABLE_SURFACE_ALIASES:
                    for control in descendants:
                        try:
                            kind = str(control.element_info.control_type or "")
                            if (
                                kind in self.EDITABLE_SURFACE_TYPES
                                and control.is_visible()
                                and control.is_enabled()
                            ):
                                matches.append(control)
                        except Exception:
                            continue

                    # A UIA Document element is a stronger semantic match for
                    # the primary document canvas than a generic Edit element.
                    # Prefer it only when unique; never guess between peers.
                    if normalized in {
                        "main document body", "document body", "main editing area"
                    } and len(matches) > 1:
                        document_controls = [
                            control for control in matches
                            if str(getattr(control.element_info, "control_type", "")) == "Document"
                        ]
                        if len(document_controls) == 1:
                            matches = document_controls
                        else:
                            measured = []
                            for control in matches:
                                try:
                                    rect = control.rectangle()
                                    area = max(0, rect.right - rect.left) * max(
                                        0, rect.bottom - rect.top
                                    )
                                    measured.append((area, control))
                                except Exception:
                                    measured = []
                                    break
                            measured.sort(key=lambda item: item[0], reverse=True)
                            # Geometry is used only when the primary surface is
                            # clearly dominant. Similar-sized editors remain
                            # ambiguous and are deliberately not clicked.
                            if (
                                len(measured) > 1
                                and measured[0][0] > measured[1][0] * 1.25
                            ):
                                matches = [measured[0][1]]
                if not matches:
                    if normalized in self.EDITABLE_SURFACE_ALIASES:
                        return ToolResponse.failure(
                            f"I couldn't identify a visible, enabled editable text surface in {title}. "
                            "The application may not expose its editing area through Windows UI Automation."
                        )
                    return ToolResponse.failure(
                        f"I couldn't find an enabled, visible control named '{normalized}' in {title}."
                    )
                if len(matches) != 1:
                    return ToolResponse.failure(
                        f"I found {len(matches)} visible controls named '{normalized}' in {title}. "
                        "Please identify the target more precisely."
                    )
                target_control = matches[0]

            if action == "double_click" and target:
                normalized = self._normalize_control_name(
                    self._normalize_mouse_target(target)
                )
                if normalized in self.SENSITIVE_LABELS or any(
                    normalized.startswith(label + " ") for label in self.SENSITIVE_LABELS
                ):
                    return ToolResponse.failure(
                        "I won't double-click a control that may submit, delete, purchase, or otherwise "
                        "perform a sensitive action. Use the normal confirmation-protected workflow."
                    )

            focused, focus_error = self._focus_target_window(window, title)
            if not focused:
                return ToolResponse.failure(focus_error)

            if action == "scroll":
                anchor = target_control or window
                before = self._vertical_scroll_percent(anchor)
                point = self._control_center(anchor)
                from pywinauto import mouse
                wheel_distance = int(amount) * (1 if direction == "up" else -1)
                mouse.scroll(coords=point, wheel_dist=wheel_distance)
                time.sleep(0.2)
                after = self._vertical_scroll_percent(anchor)
                verified = before is not None and after is not None and before != after
                message = (
                    f"I scrolled {direction} {amount} notches"
                    + (f" over '{normalized}'" if target else f" in {title}")
                    + (" and verified that the vertical scroll position changed."
                       if verified else ". The scroll input was sent, but this control did not expose "
                       "enough state to verify the resulting position.")
                )
                return ToolResponse.success(message, {
                    "window_title": title,
                    "action": "scroll",
                    "direction": direction,
                    "amount": int(amount),
                    "target": normalized if target else None,
                    "verified": verified,
                    "interaction_dispatched": True,
                })

            if target_control is None:
                return ToolResponse.failure("A named visible control is required for this mouse action.")

            before_snapshot = self._visible_ui_snapshot(window)
            if action == "right_click":
                target_control.click_input(button="right")
            elif action == "double_click":
                target_control.double_click_input()
            else:
                return ToolResponse.failure(f"Unsupported mouse action: {action}")

            time.sleep(0.25)
            current_window, current_error = self._active_window()
            if current_error:
                current_window = window
            after_snapshot = self._visible_ui_snapshot(current_window)
            verified = after_snapshot != before_snapshot
            message = (
                f"I sent a {action.replace('_', ' ')} to "
                f"'{normalized}' in {title}. "
            )
            message += (
                "I detected a change in the visible UI afterward."
                if verified else
                "The mouse input was dispatched, but I couldn't verify a resulting UI change."
            )
            return ToolResponse.success(
                message,
                {
                    "window_title": title,
                    "action": action,
                    "control": self._normalize_control_name(target),
                    "verified": verified,
                    "interaction_dispatched": True,
                },
            )
        except Exception as error:
            logger.exception("Desktop mouse interaction failed")
            return ToolResponse.failure(f"I couldn't complete the mouse action in {title}: {error}")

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
