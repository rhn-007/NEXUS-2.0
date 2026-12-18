import threading
import unittest

from hand_control.worker import HandControlWorker


class FakeCamera:
    def __init__(self, *, block=False):
        self.block = block
        self.release_called = False
        self.read_called = threading.Event()
        self.allow_read_to_finish = threading.Event()

    def read(self):
        self.read_called.set()
        if self.block:
            self.allow_read_to_finish.wait(2.0)
        return False, None

    def release(self):
        self.release_called = True
        self.allow_read_to_finish.set()


class FakeTracker:
    def __init__(self):
        self.close_called = False

    def detect(self, frame):
        return None

    def close(self):
        self.close_called = True


class HandControlWorkerTests(unittest.TestCase):
    def test_worker_starts_and_cleans_up_after_camera_read_failure(self):
        camera = FakeCamera()
        tracker = FakeTracker()
        worker = HandControlWorker(
            camera_factory=lambda: camera,
            tracker_factory=lambda: tracker,
        )

        worker.start()
        self.assertTrue(camera.read_called.wait(1.0))
        self.assertTrue(worker.stop(timeout=2.0))
        self.assertTrue(camera.release_called)
        self.assertTrue(tracker.close_called)
        self.assertFalse(worker.snapshot.running)
        self.assertFalse(worker.snapshot.activation.active)
        self.assertEqual(
            worker.snapshot.error, "Camera frame could not be read."
        )

    def test_stop_timeout_reports_worker_still_blocked(self):
        camera = FakeCamera(block=True)
        tracker = FakeTracker()
        worker = HandControlWorker(
            camera_factory=lambda: camera,
            tracker_factory=lambda: tracker,
        )

        worker.start()
        self.assertTrue(camera.read_called.wait(1.0))
        self.assertFalse(worker.stop(timeout=0.01))
        camera.allow_read_to_finish.set()
        self.assertTrue(worker.stop(timeout=2.0))
        self.assertTrue(camera.release_called)
        self.assertTrue(tracker.close_called)

    def test_startup_error_is_published_and_worker_stops(self):
        def fail_to_open():
            raise RuntimeError("camera unavailable")

        worker = HandControlWorker(camera_factory=fail_to_open)
        worker.start()
        self.assertTrue(worker.stop(timeout=2.0))
        self.assertFalse(worker.snapshot.running)
        self.assertEqual(
            worker.snapshot.error, "RuntimeError: camera unavailable"
        )
        self.assertFalse(worker.snapshot.activation.active)

    def test_cannot_start_twice_while_worker_is_running(self):
        camera = FakeCamera(block=True)
        worker = HandControlWorker(
            camera_factory=lambda: camera,
            tracker_factory=FakeTracker,
        )
        worker.start()
        self.assertTrue(camera.read_called.wait(1.0))
        try:
            with self.assertRaises(RuntimeError):
                worker.start()
        finally:
            camera.allow_read_to_finish.set()
            self.assertTrue(worker.stop(timeout=2.0))


if __name__ == "__main__":
    unittest.main()
