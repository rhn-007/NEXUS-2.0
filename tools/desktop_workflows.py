"""Reusable desktop workflow helpers for NEXUS.

The helpers prefer native Edit/RichEdit selection messages where available and
verify the resulting range before reporting success. UIA TextPattern is a
fallback, but its post-selection range is always read back and checked.
"""
import ctypes
import logging
import re
import time

logger = logging.getLogger(__name__)

from tools.response import ToolResponse


class DesktopWorkflowMixin:
    """Higher-level text, keyboard, and document actions for DesktopControlTool."""

    ORDINALS = {
        "first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4,
        "sixth": 5, "seventh": 6, "eighth": 7, "ninth": 8, "tenth": 9,
        "last": -1,
    }

    SAFE_KEYS = {
        "enter": "{ENTER}", "return": "{ENTER}", "tab": "{TAB}",
        "escape": "{ESC}", "esc": "{ESC}", "space": "{SPACE}",
        "backspace": "{BACKSPACE}", "delete": "{DELETE}",
        "up": "{UP}", "down": "{DOWN}", "left": "{LEFT}", "right": "{RIGHT}",
        "home": "{HOME}", "end": "{END}", "page up": "{PGUP}",
        "page down": "{PGDN}", "insert": "{INSERT}",
    }

    @staticmethod
    def _clean(query):
        return re.sub(r"\s+", " ", str(query or "").strip().lower()).strip(" .!?")

    @classmethod
    def _indexed_selection(cls, query, item_name):
        text = cls._clean(query)
        alternatives = "|".join(sorted(cls.ORDINALS, key=len, reverse=True))
        match = re.fullmatch(
            rf"(?:please\s+)?(?:select|highlight)\s+"
            rf"(?:(?:the|this)\s+)?({alternatives}|\d+)\s+{item_name}",
            text,
        )
        if not match:
            match = re.fullmatch(
                rf"(?:please\s+)?(?:select|highlight)\s+"
                rf"{item_name}\s+({alternatives}|\d+)",
                text,
            )
        if not match:
            return None
        value = match.group(1)
        if value in cls.ORDINALS:
            return cls.ORDINALS[value]
        number = int(value)
        return number - 1 if number > 0 else None

    @classmethod
    def _line_selection_index(cls, query):
        return cls._indexed_selection(query, "line")

    @classmethod
    def _paragraph_selection_index(cls, query):
        return cls._indexed_selection(query, "paragraph")

    @staticmethod
    def _looks_like_document_path(value):
        candidate = str(value or "").strip().strip('"').strip("'")
        return (
            "/" in candidate
            or "\\" in candidate
            or bool(re.search(r"\.[A-Za-z0-9]{1,10}$", candidate))
        )

    @staticmethod
    def _utf16_length(value):
        return len(value.encode("utf-16-le")) // 2

    @staticmethod
    def _utf16_to_index(value, offset):
        consumed = 0
        for index, character in enumerate(value):
            width = len(character.encode("utf-16-le")) // 2
            if consumed + width > offset:
                return index
            consumed += width
            if consumed == offset:
                return index + 1
        return len(value) if consumed == offset else None

    def _text_control(self, window, title):
        priorities = {"Edit": 0, "Document": 1, "Pane": 2, "Custom": 3}
        candidates = []
        try:
            controls = window.descendants()
        except Exception as error:
            return None, None, ToolResponse.failure(
                f"I couldn't inspect editable text in {title}: {error}"
            )
        for control in controls:
            try:
                if not control.is_visible() or not control.is_enabled():
                    continue
                kind = str(control.element_info.control_type or "")
                if kind not in priorities:
                    continue
                text_pattern = control.iface_text
                document_range = text_pattern.DocumentRange
                document_text = document_range.GetText(-1) or ""
                if document_text:
                    candidates.append((
                        priorities[kind], control, text_pattern,
                        document_range, document_text,
                    ))
            except Exception:
                continue
        if not candidates:
            return None, None, ToolResponse.failure(
                f"I couldn't find an editable text control in {title} that exposes "
                "its document text through Windows UI Automation."
            )
        priority = min(item[0] for item in candidates)
        best = [item for item in candidates if item[0] == priority]
        if len(best) != 1:
            return None, None, ToolResponse.failure(
                f"I found multiple equally suitable text controls in {title}; "
                "I didn't change the selection."
            )
        return best[0], best[0][4], None

    @staticmethod
    def _selected_texts(text_pattern):
        """Read selected UIA ranges from both COM arrays and Python sequences.

        UIA returns IUIAutomationTextRangeArray, which exposes Length and
        GetElement(index); it is not necessarily iterable in pywinauto.
        """
        ranges = text_pattern.GetSelection()
        if ranges is None:
            return []
        try:
            count = int(ranges.Length)
            get_element = ranges.GetElement
            selected = [get_element(index) for index in range(count)]
        except (AttributeError, TypeError, ValueError):
            # Keep compatibility with test doubles and providers that expose
            # a normal Python sequence instead of a COM range array.
            try:
                selected = list(ranges)
            except TypeError as error:
                raise TypeError(
                    "Windows returned an unsupported UI Automation selection array."
                ) from error
        return [item.GetText(-1) or "" for item in selected]

    def _select_offsets(self, control, text_pattern, document_range,
                        document_text, start, end, expected, title):
        """Select exact UTF-16 offsets and verify the actual selected range."""
        start_units = self._utf16_length(document_text[:start])
        end_units = self._utf16_length(document_text[:end])

        # Standard Edit and RichEdit controls support EM_SETSEL. Unlike some
        # UIA providers, these messages target the actual native text control.
        try:
            handle = int(control.handle)
            class_name = str(control.class_name() or "").casefold()
            if handle and ("edit" in class_name or "richedit" in class_name):
                user32 = ctypes.windll.user32
                send_message = user32.SendMessageW
                send_message.argtypes = [
                    ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t
                ]
                send_message.restype = ctypes.c_ssize_t
                control.set_focus()
                send_message(handle, 0x00B1, start_units, end_units)  # EM_SETSEL
                start_value = ctypes.c_uint()
                end_value = ctypes.c_uint()
                send_message(
                    handle, 0x00B0,
                    ctypes.cast(ctypes.byref(start_value), ctypes.c_void_p).value,
                    ctypes.cast(ctypes.byref(end_value), ctypes.c_void_p).value,
                )  # EM_GETSEL
                if start_value.value == start_units and end_value.value == end_units:
                    actual_texts = self._selected_texts(text_pattern)
                    if len(actual_texts) == 1 and actual_texts[0] == expected:
                        return ToolResponse.success(
                            f"I selected the requested text in {title}.",
                            {"window_title": title, "selected_text": expected,
                             "verified": True, "method": "win32_edit_selection"},
                        )
                    send_message(handle, 0x00B1, end_units, end_units)
                    return ToolResponse.failure(
                        f"Windows did not confirm the exact native text selection in {title}."
                    )
        except Exception:
            pass

        # UIA fallback. Crucially, read the selection back after Select(); a
        # provider that silently selects the entire document must not pass.
        try:
            selected_range = document_range.Clone()
            selected_range.MoveEndpointByUnit(1, 0, -len(document_text))
            selected_range.MoveEndpointByUnit(0, 0, start)
            selected_range.MoveEndpointByUnit(1, 0, end)
            if (selected_range.GetText(-1) or "") != expected:
                return ToolResponse.failure(
                    f"I located the requested text in {title}, but Windows did not "
                    "create an exact selection. I did not report it as selected."
                )
            selected_range.Select()
            actual_texts = self._selected_texts(text_pattern)
            if len(actual_texts) != 1 or actual_texts[0] != expected:
                # Collapse the unexpected selection to avoid leaving a whole
                # document highlighted after a faulty provider response.
                try:
                    control.set_focus()
                    from pywinauto.keyboard import send_keys
                    send_keys("{RIGHT}")
                except Exception:
                    logger.debug("Could not collapse an unexpected UIA selection.", exc_info=True)
                return ToolResponse.failure(
                    f"Windows did not preserve the exact selection in {title}. "
                    "I cleared the unexpected selection and did not claim success."
                )
            return ToolResponse.success(
                f"I selected the requested text in {title}.",
                {"window_title": title, "selected_text": expected,
                 "verified": True, "method": "uia_verified_selection"},
            )
        except Exception as error:
            return ToolResponse.failure(
                f"I found the requested text in {title}, but couldn't verify "
                f"the actual selection: {error}"
            )

    def _select_document_text(self, selector, description):
        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)
        title = self._window_title(window) or "the active window"
        focused, focus_error = self._focus_target_window(window, title)
        if not focused:
            return ToolResponse.failure(focus_error)
        candidate, document_text, failure = self._text_control(window, title)
        if failure:
            return failure
        _, control, text_pattern, document_range, document_text = candidate
        try:
            result = selector(document_text)
        except Exception as error:
            return ToolResponse.failure(f"I couldn't locate {description} in {title}: {error}")
        if result is None:
            return ToolResponse.failure(
                f"I couldn't find {description} in {title}."
            )
        start, end, expected, metadata = result
        if start < 0 or end <= start or end > len(document_text):
            return ToolResponse.failure(
                f"The {description} range was invalid; I left the selection unchanged."
            )
        response = self._select_offsets(
            control, text_pattern, document_range, document_text,
            start, end, expected, title,
        )
        if response.success:
            response.data.update(metadata)
        return response

    def select_text(self, target):
        if not target:
            return ToolResponse.failure("Tell me which word or phrase to select.")

        def locate(document):
            start = document.find(target)
            if start < 0:
                return None
            return start, start + len(target), target, {
                "occurrence_count": document.count(target),
                "occurrence_index": 1,
            }

        return self._select_document_text(locate, f"the exact text '{target}'")

    def select_paragraph(self, paragraph_index):
        def locate(document):
            paragraphs = []
            for match in re.finditer(
                r"(?P<body>.*?)(?:\r?\n[ \t]*\r?\n|\Z)",
                document, re.DOTALL,
            ):
                body = match.group("body")
                left = len(body) - len(body.lstrip())
                right = len(body.rstrip())
                if right > left:
                    start = match.start("body") + left
                    end = match.start("body") + right
                    paragraphs.append((start, end, document[start:end]))
            if not paragraphs:
                return None
            index = paragraph_index if paragraph_index >= 0 else len(paragraphs) - 1
            if index >= len(paragraphs):
                return None
            start, end, value = paragraphs[index]
            return start, end, value, {
                "paragraph_index": index + 1,
                "paragraph_count": len(paragraphs),
            }

        return self._select_document_text(locate, "the requested paragraph")

    def select_line(self, line_index):
        def locate(document):
            lines = document.splitlines(keepends=True)
            if not lines:
                return None
            index = line_index if line_index >= 0 else len(lines) - 1
            if index >= len(lines):
                return None
            start = sum(len(line) for line in lines[:index])
            value = lines[index].rstrip("\r\n")
            if not value:
                return None
            return start, start + len(value), value, {
                "line_index": index + 1, "line_count": len(lines),
            }

        return self._select_document_text(locate, "the requested line")

    def press_key(self, requested):
        key = re.sub(r"\s+", " ", str(requested or "").strip().casefold())
        if key not in self.SAFE_KEYS:
            return ToolResponse.failure(
                "That key isn't in the supported safe-key list. Use a named key "
                "such as Enter, Tab, Escape, an arrow, Home or End."
            )
        return self.send_shortcut(self.SAFE_KEYS[key], f"press {key}")

    def move_cursor(self, destination):
        destination = str(destination or "").casefold()
        keys = {
            "start": "^{HOME}", "beginning": "^{HOME}",
            "end": "^{END}",
        }
        if destination not in keys:
            return ToolResponse.failure("Choose the start or end of the document.")
        return self.send_shortcut(keys[destination], f"move cursor to {destination}")

    def replace_selected_text(self, replacement):
        if replacement is None or replacement == "":
            return ToolResponse.failure("Tell me the replacement text.")
        return self.type_text(replacement)

    def _wait_for_file_dialog(self, action, timeout=3.0):
        """Find the active Windows file dialog, including owned/modal dialogs.

        UIA's top-level window enumeration can omit an owned common dialog or
        expose its focused child rather than the dialog wrapper. Resolve the
        foreground HWND directly first, then inspect its root owner before
        falling back to enumerating visible top-level windows.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            candidates = []
            try:
                foreground = int(self._foreground_window_handle() or 0)
                if foreground:
                    root = foreground
                    try:
                        user32 = ctypes.windll.user32
                        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
                        user32.GetAncestor.restype = ctypes.c_void_p
                        root = int(user32.GetAncestor(foreground, 2) or foreground)
                    except Exception:
                        pass
                    for handle in dict.fromkeys((foreground, root)):
                        for backend in ("uia", "win32"):
                            try:
                                wrapper = self._desktop(backend).window(handle=handle).wrapper_object()
                                if wrapper.is_visible():
                                    candidates.append(wrapper)
                                    break
                            except Exception:
                                continue
                try:
                    candidates.extend(self._desktop("uia").windows())
                except Exception:
                    pass

                seen = set()
                for candidate in candidates:
                    try:
                        handle = int(candidate.handle)
                        if handle in seen or not candidate.is_visible():
                            continue
                        seen.add(handle)
                        foreground = int(self._foreground_window_handle() or 0)
                        root = foreground
                        try:
                            root = int(user32.GetAncestor(foreground, 2) or foreground)
                        except Exception:
                            pass
                        if handle not in (foreground, root):
                            continue

                        class_name = str(candidate.class_name() or "")
                        title = str(candidate.window_text() or "").strip().casefold()
                        title_matches = (
                            title == action
                            or title.startswith(action + " ")
                            or title.endswith(" - " + action)
                            or (action == "save" and "save" in title)
                        )
                        if class_name == "#32770" or title_matches:
                            edits = candidate.descendants(control_type="Edit")
                            if edits:
                                return candidate
                    except Exception:
                        continue
            except Exception:
                pass
            time.sleep(0.1)
        return None

    def _submit_path_to_file_dialog(self, dialog, path):
        """Fill a uniquely identified filename field and submit the dialog."""
        try:
            edits = dialog.descendants(control_type="Edit")
        except Exception:
            edits = []
        named = []
        for edit in edits:
            try:
                name = str(
                    getattr(edit.element_info, "name", "") or ""
                ).casefold()
                if "file name" in name or "filename" in name:
                    named.append(edit)
            except Exception:
                continue
        if len(named) == 1:
            named[0].set_focus()
            named[0].set_edit_text(str(path))
        elif len(edits) == 1:
            edits[0].set_focus()
            edits[0].set_edit_text(str(path))
        else:
            return False
        from pywinauto.keyboard import send_keys
        send_keys("{ENTER}")
        return True

    def _wait_for_opened_document(self, filename, timeout=3.0):
        deadline = time.monotonic() + timeout
        expected = str(filename).casefold()
        while time.monotonic() < deadline:
            try:
                for window in self._desktop("uia").windows():
                    title = str(window.window_text() or "").casefold()
                    if expected in title and window.is_visible():
                        return True
            except Exception:
                pass
            time.sleep(0.1)
        return False

    def replace_text(self, target, replacement):
        """Replace the first exact occurrence, only after selecting it successfully."""
        if not target:
            return ToolResponse.failure("Tell me which exact text to replace.")
        if replacement is None or replacement == "":
            return ToolResponse.failure("Tell me the replacement text.")
        selected = self.select_text(target)
        if not selected.success:
            return selected
        occurrences = int(selected.data.get("occurrence_count", 1))
        if occurrences > 1:
            return ToolResponse.failure(
                f"The exact text appears {occurrences} times. I selected the first "
                "match but did not replace anything; specify a more distinctive phrase."
            )
        return self.type_text(replacement)

    @staticmethod
    def _resolve_document_path(file_path):
        """Resolve a supplied filename against common user document locations."""
        import os
        from pathlib import Path

        supplied = Path(str(file_path).strip().strip('"')).expanduser()
        if supplied.is_absolute():
            return supplied if supplied.is_file() else None
        if supplied.is_file():
            return supplied.resolve()

        home = Path.home()
        roots = [
            Path.cwd(),
            home / "Documents",
            home / "Desktop",
            home / "Downloads",
        ]
        for variable in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
            location = os.environ.get(variable)
            if location:
                root = Path(location)
                roots.extend((root, root / "Documents", root / "Desktop"))

        checked = set()
        for root in roots:
            try:
                candidate = (root / supplied).resolve()
                key = str(candidate).casefold()
                if key in checked:
                    continue
                checked.add(key)
                if candidate.is_file():
                    return candidate
            except (OSError, RuntimeError):
                continue
        return None

    def open_document(self, file_path):
        from pathlib import Path
        requested_path = Path(str(file_path).strip().strip('"')).expanduser()
        path = self._resolve_document_path(file_path)
        if path is None:
            return ToolResponse.failure(
                f"I couldn't find the file: {requested_path}. I checked the current "
                "folder, Documents, Desktop, Downloads, and available OneDrive folders. "
                "You can also provide the full file path."
            )
        result = self.send_shortcut("^o", "open document")
        if not result.success:
            return result
        dialog = self._wait_for_file_dialog("open")
        if dialog is None:
            return ToolResponse.failure(
                "The Open dialog did not appear in the foreground. I did not type "
                "the path into the document."
            )
        try:
            if not self._submit_path_to_file_dialog(dialog, path):
                return ToolResponse.failure(
                    "I found the Open dialog but couldn't uniquely identify its "
                    "filename field. I did not enter the path."
                )
            opened = self._wait_for_opened_document(path.name)
            return ToolResponse.success(
                f"I submitted {path} to the Open dialog."
                + (" The document window is now visible." if opened else
                   " I couldn't verify that the document opened; please check the application."),
                {"file_path": str(path), "verified": opened},
            )
        except Exception as error:
            return ToolResponse.failure(f"I couldn't open {path}: {error}")

    def save_document_as(self, file_path):
        from pathlib import Path
        path = Path(str(file_path).strip().strip('"')).expanduser()
        if path.exists():
            return ToolResponse.failure(
                f"The destination already exists: {path}. I won't overwrite it "
                "without a separate confirmation workflow."
            )
        if not path.parent.exists():
            return ToolResponse.failure(
                f"The destination folder doesn't exist: {path.parent}"
            )
        window, error = self._active_window()
        if error:
            return ToolResponse.failure(error)
        title = self._window_title(window) or ""
        # Word assigns Ctrl+Shift+S to Apply Styles. F12 is its Save As
        # command; other applications retain the conventional Ctrl+Shift+S.
        shortcut = "{F12}" if "word" in title.casefold() else "^+s"
        result = self.send_shortcut(shortcut, "save as")
        if not result.success:
            return result
        dialog = self._wait_for_file_dialog("save")
        if dialog is None:
            return ToolResponse.failure(
                "The Save As dialog did not appear in the foreground. I did not "
                "type the destination path."
            )
        try:
            if not self._submit_path_to_file_dialog(dialog, path):
                return ToolResponse.failure(
                    "I found the Save As dialog but couldn't uniquely identify its "
                    "filename field. I did not enter the path."
                )
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not path.is_file():
                time.sleep(0.1)
            saved = path.is_file()
            return ToolResponse.success(
                f"I submitted the Save As path {path}."
                + (" The file now exists." if saved else
                   " I couldn't verify the file was created; please check the dialog."),
                {"file_path": str(path), "verified": saved},
            )
        except Exception as error:
            return ToolResponse.failure(f"I couldn't save as {path}: {error}")

    def switch_to_window(self, requested_title):
        """Switch to one uniquely identified visible application window."""
        target = str(requested_title or "").strip().casefold()
        if not target:
            return ToolResponse.failure("Tell me which application window to switch to.")
        try:
            desktop = self._desktop("uia")
            matches = []
            for candidate in desktop.windows():
                try:
                    title = str(candidate.window_text() or "").strip()
                    if title and target in title.casefold() and candidate.is_visible():
                        matches.append((candidate, title))
                except Exception:
                    continue
            if not matches:
                return ToolResponse.failure(
                    f"I couldn't find an open window matching '{requested_title}'."
                )
            if len(matches) != 1:
                titles = ", ".join(title for _, title in matches[:5])
                return ToolResponse.failure(
                    f"More than one open window matches '{requested_title}': {titles}. "
                    "Please specify a more distinctive window title."
                )
            window, title = matches[0]
            window.set_focus()
            time.sleep(0.1)
            handle = int(window.handle)
            if self._foreground_window_handle() != handle:
                return ToolResponse.failure(
                    f"I found {title}, but Windows did not give it focus."
                )
            _, process_id = self._native_foreground_details(handle)
            info = {"handle": handle, "title": title, "process_id": process_id}
            self._last_window_info = info
            with self._window_lock:
                self._last_external_window = dict(info)
            return ToolResponse.success(
                f"I switched to {title}.",
                {"window_title": title, "process_id": process_id, "verified": True},
            )
        except Exception as error:
            return ToolResponse.failure(
                f"I couldn't switch to '{requested_title}': {error}"
            )

    def save_document_as(self, file_path):
        from pathlib import Path
        path = Path(str(file_path).strip().strip('"')).expanduser()
        if path.exists():
            return ToolResponse.failure(
                f"The destination already exists: {path}. I won't overwrite it "
                "without a separate confirmation workflow."
            )
        if not path.parent.exists():
            return ToolResponse.failure(
                f"The destination folder doesn't exist: {path.parent}"
            )
        result = self.send_shortcut("^+s", "save as")
        if not result.success:
            return result
        time.sleep(0.4)
        try:
            from pywinauto.keyboard import send_keys
            previous = self._paste_text_via_clipboard(str(path))
            send_keys("^v")
            time.sleep(0.15)
            send_keys("{ENTER}")
            if previous is not None:
                self._set_clipboard_text(previous)
            time.sleep(0.25)
            saved = path.is_file()
            return ToolResponse.success(
                f"I submitted the Save As path {path}."
                + (" The file now exists." if saved else
                   " Check the dialog to confirm the save completed."),
                {"file_path": str(path), "verified": saved},
            )
        except Exception as error:
            return ToolResponse.failure(f"I couldn't enter the Save As path: {error}")