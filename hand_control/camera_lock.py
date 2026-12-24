"""Cross-process guard so only one hand worker owns the camera at a time."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

LOCK_PATH = Path(tempfile.gettempdir()) / "nexus_hand_camera.lock"


class CameraLock:
    """Advisory file lock; the operating system frees it if a process dies."""

    def __init__(self, path=LOCK_PATH):
        self.path = Path(path)
        self._handle = None

    def acquire(self) -> None:
        handle = open(self.path, "a+")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            handle.close()
            raise RuntimeError(
                "Another NEXUS hand worker is already using the camera."
            ) from error
        self._handle = handle

    def release(self) -> None:
        if self._handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self._handle.close()
            self._handle = None
