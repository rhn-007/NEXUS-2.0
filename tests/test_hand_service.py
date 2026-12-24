import io
import json
import threading
import time
import unittest
from types import SimpleNamespace

from hand_control.activation import ActivationStatus
from hand_control.protocol import HandWorkerSnapshot, snapshot_to_payload
from hand_control.service import HandControlService


class FakeProcess:
    def __init__(self, payloads):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO(
            "".join(json.dumps(snapshot_to_payload(item)) + "\n" for item in payloads)
        )
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9


class FakeController:
    def __init__(self):
        self.started = False
        self.stopped = False
        self.updates = []
        self.updated = threading.Event()

    def start(self):
        self.started = True

    def stop(self, timeout=2.0):
        self.stopped = True
        return True

    def update(self, snapshot):
        self.updates.append(snapshot)
        self.updated.set()


def make_snapshot(running, active):
    return HandWorkerSnapshot(
        detections=(),
        activation=ActivationStatus(
            active=active,
            prompt="active" if active else "disabled",
            hold_progress=0.0,
        ),
        fps=30.0,
        hands_detected=0,
        running=running,
    )


class HandControlServiceTests(unittest.TestCase):
    def test_default_controller_is_spatial_only(self):
        from hand_control.spatial import SpatialInteractionController
        service = HandControlService(process_factory=lambda *args, **kwargs: None)
        self.assertIsInstance(service.controller, SpatialInteractionController)
        self.assertFalse(hasattr(service.controller, "move_pointer_normalized"))
        self.assertFalse(hasattr(service.controller, "click_pointer_normalized"))

    def test_service_bridges_snapshots_and_stops_subprocess(self):
        process = FakeProcess([
            make_snapshot(True, True),
            make_snapshot(False, False),
        ])
        controller = FakeController()
        commands = []

        def process_factory(command, **kwargs):
            commands.append((command, kwargs))
            return process

        service = HandControlService(
            controller=controller,
            python_executable=r"D:\NEXUS_MODELS\hand_control\venv\Scripts\python.exe",
            process_factory=process_factory,
            repository_root=r"C:\NEXUS",
        )
        service.start()
        self.assertTrue(controller.started)
        self.assertTrue(controller.updated.wait(1.0))

        deadline = time.monotonic() + 1.0
        while service.is_running and time.monotonic() < deadline:
            time.sleep(0.005)

        self.assertFalse(service.snapshot.running)
        self.assertTrue(service.stop(timeout=1.0))
        self.assertTrue(controller.stopped)
        self.assertEqual(commands[0][0][-2:], ["-m", "hand_control.worker_process"])
        self.assertIn("stop", process.stdin.getvalue())

    def test_debug_preview_flag_is_passed_to_worker_process(self):
        process = FakeProcess([make_snapshot(False, False)])
        controller = FakeController()
        service = HandControlService(
            controller=controller,
            process_factory=lambda command, **kwargs: (
                self.assertIn("--preview", command) or process
            ),
            debug_preview=True,
        )
        service.start()
        deadline = time.monotonic() + 1.0
        while service.is_running and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(service.stop(timeout=1.0))
        self.assertTrue(controller.started)
        self.assertTrue(controller.stopped)

    def test_process_start_failure_stops_controller(self):
        controller = FakeController()

        def fail_start(*args, **kwargs):
            raise OSError("hand Python not found")

        service = HandControlService(
            controller=controller,
            process_factory=fail_start,
        )
        with self.assertRaisesRegex(OSError, "hand Python not found"):
            service.start()
        self.assertTrue(controller.started)
        self.assertTrue(controller.stopped)


    def test_worker_exit_before_first_snapshot_is_reported(self):
        process = FakeProcess([])
        controller = FakeController()
        service = HandControlService(
            controller=controller,
            process_factory=lambda command, **kwargs: process,
        )
        service.start()
        deadline = time.monotonic() + 1.0
        while service.is_running and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertFalse(service.snapshot.running)
        self.assertIn("before publishing a status", service.snapshot.error)
        self.assertTrue(service.stop(timeout=1.0))

    def test_protocol_round_trip_preserves_activation_and_position(self):
        original = HandWorkerSnapshot(
            detections=(),
            activation=ActivationStatus(True, "active", 0.5, "activated"),
            fps=28.5,
            hands_detected=1,
            running=True,
            pointer_position=(0.2, 0.7),
            pointer_handedness="Left",
        )
        from hand_control.protocol import snapshot_from_payload
        restored = snapshot_from_payload(snapshot_to_payload(original))
        self.assertEqual(restored.activation, original.activation)
        self.assertEqual(restored.pointer_position, original.pointer_position)
        self.assertEqual(restored.pointer_handedness, original.pointer_handedness)
        self.assertEqual(restored.fps, original.fps)

    def test_protocol_round_trip_preserves_spatial_hand_positions(self):
        original = HandWorkerSnapshot(
            detections=(),
            activation=ActivationStatus(True, "active", 0.0),
            fps=30.0,
            hands_detected=2,
            running=True,
            hand_positions=(("Left", 0.25, 0.4, -0.1), ("Right", 0.75, 0.6, 0.1)),
        )
        from hand_control.protocol import snapshot_from_payload
        restored = snapshot_from_payload(snapshot_to_payload(original))
        self.assertEqual(restored.hand_positions, original.hand_positions)

    def test_invalid_pointer_payload_is_rejected(self):
        from hand_control.protocol import snapshot_from_payload
        payload = snapshot_to_payload(make_snapshot(True, True))
        payload["pointer_position"] = [1.5, 0.5]
        with self.assertRaises(ValueError):
            snapshot_from_payload(payload)


if __name__ == "__main__":
    unittest.main()
