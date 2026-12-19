import threading
import time
import unittest
from types import SimpleNamespace

from hand_control.service import HandControlService


class FakeWorker:
    def __init__(self, fail_start=False):
        self.fail_start = fail_start
        self.snapshot = SimpleNamespace(running=False, activation=None)
        self.started = False
        self.stopped = False

    def start(self):
        if self.fail_start:
            raise RuntimeError("camera startup failed")
        self.started = True
        self.snapshot = SimpleNamespace(running=True, activation=None)

    def stop(self, timeout=5.0):
        self.stopped = True
        self.snapshot = SimpleNamespace(running=False, activation=None)
        return True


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


class HandControlServiceTests(unittest.TestCase):
    def test_service_starts_bridge_and_stops_all_components(self):
        worker = FakeWorker()
        controller = FakeController()
        service = HandControlService(
            worker=worker, controller=controller, poll_interval=0.005
        )

        service.start()
        self.assertTrue(worker.started)
        self.assertTrue(controller.started)
        self.assertTrue(controller.updated.wait(1.0))

        self.assertTrue(service.stop(timeout=1.0))
        self.assertTrue(worker.stopped)
        self.assertTrue(controller.stopped)
        self.assertFalse(service.is_running)

    def test_worker_start_failure_stops_controller(self):
        worker = FakeWorker(fail_start=True)
        controller = FakeController()
        service = HandControlService(worker=worker, controller=controller)

        with self.assertRaisesRegex(RuntimeError, "camera startup failed"):
            service.start()

        self.assertTrue(controller.started)
        self.assertTrue(controller.stopped)
        self.assertFalse(service.is_running)

    def test_poll_interval_must_be_positive(self):
        with self.assertRaises(ValueError):
            HandControlService(
                worker=FakeWorker(), controller=FakeController(),
                poll_interval=0,
            )


if __name__ == "__main__":
    unittest.main()
