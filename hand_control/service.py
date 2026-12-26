"""Main-process bridge to the dedicated hand-control Python environment.

Camera inference runs in the configured D: virtual environment subprocess.
The host process applies snapshots to the interaction dispatcher, which
touches Windows only when it has been given a desktop backend.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import json
import os
import subprocess
import threading

from . import config
from .activation import ActivationStatus
from .dispatcher import InteractionDispatcher
from .protocol import HandWorkerSnapshot, snapshot_from_payload


class LatestSnapshot:
    """One-slot mailbox: newest state wins, one-off events are never dropped."""

    def __init__(self):
        self._changed = threading.Condition()
        self._snapshot = None
        self._closed = False

    @staticmethod
    def _interrupted(snapshot):
        return not snapshot.running or bool(snapshot.error)

    def put(self, snapshot):
        with self._changed:
            old = self._snapshot
            if old is not None and not (
                    self._interrupted(old) or self._interrupted(snapshot)):
                activation = snapshot.activation
                if old.activation.event and not activation.event:
                    activation = replace(activation, event=old.activation.event)
                # Gesture events from before hand control switched off are stale.
                live = old.activation.active and snapshot.activation.active
                snapshot = replace(
                    snapshot, activation=activation,
                    motion_events=(old.motion_events if live else ())
                    + snapshot.motion_events,
                    two_hand_events=(old.two_hand_events if live else ())
                    + snapshot.two_hand_events,
                )
            self._snapshot = snapshot
            self._changed.notify_all()

    def close(self):
        with self._changed:
            self._closed = True
            self._changed.notify_all()

    def take(self, timeout):
        with self._changed:
            self._changed.wait_for(
                lambda: self._snapshot is not None or self._closed, timeout)
            snapshot, self._snapshot = self._snapshot, None
            return snapshot, self._closed


class HandControlService:
    """Own the hand subprocess and route its snapshots to the controller."""

    def __init__(
        self,
        *,
        controller: InteractionDispatcher | None = None,
        python_executable=None,
        process_factory=subprocess.Popen,
        repository_root=None,
        debug_preview: bool = False,
        environment: dict | None = None,
    ):
        self.controller = controller or InteractionDispatcher()
        self.python_executable = Path(python_executable or config.HAND_PYTHON)
        self.process_factory = process_factory
        self.repository_root = Path(
            repository_root or Path(__file__).resolve().parents[1]
        )
        self.debug_preview = bool(debug_preview)
        self.environment = dict(environment or {})
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._process = None
        self._bridge_thread = None
        self._snapshot = HandWorkerSnapshot(
            detections=(),
            activation=ActivationStatus(
                active=False, prompt="HAND CONTROL DISABLED",
                hold_progress=0.0,
            ),
            fps=0.0,
            hands_detected=0,
            running=False,
        )
        self.last_error = None

    @property
    def snapshot(self):
        with self._lock:
            return self._snapshot

    @property
    def is_running(self):
        thread = self._bridge_thread
        return thread is not None and thread.is_alive()

    def start(self):
        if self.is_running:
            raise RuntimeError("Hand-control service is already running.")
        self._stop_event.clear()
        self.last_error = None
        self._publish(HandWorkerSnapshot(
            detections=(),
            activation=ActivationStatus(
                active=False, prompt="HAND CONTROL DISABLED", hold_progress=0.0,
            ),
            fps=0.0, hands_detected=0, running=False,
        ))
        self.controller.start()
        command = [
            str(self.python_executable), "-m", "hand_control.worker_process"
        ]
        if self.debug_preview:
            command.append("--preview")
        try:
            self._process = self.process_factory(
                command,
                cwd=str(self.repository_root),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
                **({"env": {**os.environ, **self.environment}} if self.environment else {}),
            )
        except Exception:
            self.controller.stop(timeout=2.0)
            raise
        self._bridge_thread = threading.Thread(
            target=self._bridge_snapshots,
            name="NEXUS-HandControl-IPC",
            daemon=True,
        )
        self._bridge_thread.start()

    def stop(self, timeout: float | None = 5.0) -> bool:
        if timeout is not None and timeout < 0:
            raise ValueError("timeout cannot be negative.")
        self._stop_event.set()
        process = self._process
        process_stopped = True
        if process is not None and process.poll() is None:
            try:
                if process.stdin:
                    process.stdin.write("stop\n")
                    process.stdin.flush()
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=1.0)
            except (BrokenPipeError, OSError):
                try:
                    process.terminate()
                    process.wait(timeout=1.0)
                except Exception:
                    process_stopped = False
        bridge = self._bridge_thread
        if bridge is not None and bridge is not threading.current_thread():
            bridge.join(timeout)
        controller_stopped = self.controller.stop(timeout=timeout)
        bridge_stopped = bridge is None or not bridge.is_alive()
        if process is not None:
            process_stopped = process.poll() is not None
        return process_stopped and bridge_stopped and controller_stopped

    def _publish(self, snapshot):
        with self._lock:
            self._snapshot = snapshot

    def _read_snapshots(self, process, inbox):
        """Drain the pipe at once so a slow action cannot build up stale frames."""
        try:
            while not self._stop_event.is_set():
                line = process.stdout.readline()
                if not line:
                    break
                try:
                    snapshot = snapshot_from_payload(json.loads(line))
                except (json.JSONDecodeError, TypeError, ValueError) as error:
                    self.last_error = f"Invalid hand-worker snapshot: {error}"
                    continue
                inbox.put(snapshot)
                if not snapshot.running:
                    break
        except (OSError, ValueError) as error:
            self.last_error = f"Hand-worker bridge failed: {error}"
        finally:
            inbox.close()

    def _bridge_snapshots(self):
        process = self._process
        received_snapshot = False
        inbox = LatestSnapshot()
        threading.Thread(
            target=self._read_snapshots, args=(process, inbox),
            name="NEXUS-HandControl-Reader", daemon=True,
        ).start()
        while not self._stop_event.is_set():
            snapshot, closed = inbox.take(timeout=0.1)
            if snapshot is None:
                if closed:
                    break
                continue
            received_snapshot = True
            self._publish(snapshot)
            self.controller.update(snapshot)
            if not snapshot.running:
                break

        if not received_snapshot and not self._stop_event.is_set():
            return_code = process.poll() if process is not None else None
            self.last_error = self.last_error or (
                "Hand-worker process exited before publishing a status"
                + (f" (exit code {return_code})." if return_code is not None else ".")
            )
            self._publish(HandWorkerSnapshot(
                detections=(),
                activation=ActivationStatus(
                    active=False, prompt="HAND CONTROL DISABLED",
                    hold_progress=0.0,
                ),
                fps=0.0,
                hands_detected=0,
                running=False,
                error=self.last_error,
            ))

        current = self.snapshot
        if current.running:
            current = HandWorkerSnapshot(
                detections=(),
                activation=ActivationStatus(
                    active=False, prompt="HAND CONTROL DISABLED",
                    hold_progress=0.0,
                ),
                fps=current.fps,
                hands_detected=0,
                running=False,
                error=(
                    None if self._stop_event.is_set()
                    else self.last_error or "Hand-worker process stopped unexpectedly."
                ),
            )
            self._publish(current)
        self.controller.update(current)
        self.controller.stop(timeout=2.0)
