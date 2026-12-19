"""Lifecycle coordinator for NEXUS background hand tracking and actions.

The service connects the camera worker to the gesture controller without
running camera inference or desktop operations on the UI thread. A UI can
start/stop this service and poll its immutable worker snapshot.
"""

from __future__ import annotations

import threading

from .controller import HandControlController
from .worker import HandControlWorker


class HandControlService:
    """Own and coordinate the hand worker, controller and snapshot bridge."""

    def __init__(
        self,
        *,
        worker: HandControlWorker | None = None,
        controller: HandControlController | None = None,
        poll_interval: float = 1.0 / 30.0,
    ):
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive.")
        self.worker = worker or HandControlWorker()
        self.controller = controller or HandControlController()
        self.poll_interval = float(poll_interval)
        self._stop_event = threading.Event()
        self._bridge_thread = None
        self._lifecycle_lock = threading.Lock()

    @property
    def snapshot(self):
        """Return the worker's latest immutable recognition snapshot."""
        return self.worker.snapshot

    @property
    def is_running(self):
        thread = self._bridge_thread
        return thread is not None and thread.is_alive()

    def start(self):
        """Start controller, camera worker and the lightweight snapshot bridge."""
        with self._lifecycle_lock:
            if self.is_running:
                raise RuntimeError("Hand-control service is already running.")
            self._stop_event.clear()
            self.controller.start()
            try:
                self.worker.start()
            except Exception:
                self.controller.stop(timeout=2.0)
                raise

            self._bridge_thread = threading.Thread(
                target=self._bridge_snapshots,
                name="NEXUS-HandControl-Bridge",
                daemon=True,
            )
            self._bridge_thread.start()

    def stop(self, timeout: float | None = 5.0) -> bool:
        """Disable gesture actions and stop all owned background threads."""
        if timeout is not None and timeout < 0:
            raise ValueError("timeout cannot be negative.")
        self._stop_event.set()
        worker_stopped = self.worker.stop(timeout=timeout)

        bridge = self._bridge_thread
        if bridge is not None and bridge is not threading.current_thread():
            bridge.join(timeout)

        controller_stopped = self.controller.stop(timeout=timeout)
        bridge_stopped = bridge is None or not bridge.is_alive()
        return worker_stopped and bridge_stopped and controller_stopped

    def _bridge_snapshots(self):
        while not self._stop_event.is_set():
            current = self.worker.snapshot
            self.controller.update(current)
            if not current.running:
                break
            self._stop_event.wait(self.poll_interval)

        # Fail closed if the camera worker exits unexpectedly.
        self.controller.update(self.worker.snapshot)
        self.controller.stop(timeout=2.0)
