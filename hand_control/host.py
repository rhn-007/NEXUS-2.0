"""Hand control as a service: no UI code, so any front end can own it."""
from __future__ import annotations

from .dispatcher import InteractionDispatcher
from .service import HandControlService
from .settings import load_settings, save_settings
from .windows_backend import create_desktop


class HandIntelligence:
    def __init__(self, *, settings=None, desktop=None, windows=True,
                 service_factory=HandControlService, preview=False):
        self.settings = (settings or load_settings()).validated()
        if desktop is None and windows:
            desktop = create_desktop()
        self.dispatcher = InteractionDispatcher(desktop=desktop, settings=self.settings)
        self._service_factory = service_factory
        self._preview = preview
        self.service = None

    @property
    def running(self):
        return self.service is not None and self.service.is_running

    def start(self):
        """Open the camera. Does nothing if already running."""
        if self.running:
            return
        self.service = self._service_factory(
            controller=self.dispatcher, debug_preview=self._preview,
            environment=self.settings.worker_environment())
        self.service.start()

    def stop(self):
        """Release every held object and the camera. Safe to call repeatedly."""
        self.dispatcher.cancel_all("hand control disabled")
        service, self.service = self.service, None
        stopped = service.stop(timeout=5.0) if service else True
        self.dispatcher.stop()
        return stopped

    def update_settings(self, settings, *, save=True):
        settings = settings.validated()
        restart = self.running and settings.worker_environment() != self.settings.worker_environment()
        self.settings = settings
        self.dispatcher.apply_settings(settings)
        if save:
            save_settings(settings)
        if restart:
            self.stop()
            self.start()

    def poll(self):
        """Call regularly from the UI: stall watchdog and emergency hotkey."""
        self.dispatcher.watchdog()
        desktop = self.dispatcher.desktop
        if self.running and desktop is not None and desktop.emergency_keys_down():
            self.stop()
            return "emergency"
        return None

    @property
    def snapshot(self):
        return self.service.snapshot if self.service else None

    @property
    def error(self):
        if self.service is None:
            return None
        return self.service.snapshot.error or self.service.last_error
