"""End-to-end backend tests with synthetic landmarks and mocked time."""

import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from hand_control import config, worker_process
from hand_control.camera_lock import CameraLock
from hand_control.controller import HandControlController
from hand_control.gesture_library import GestureLibrary
from hand_control.gesture_recognizer import Gesture, GestureRecognizer
from hand_control.landmarks import HandLandmarks, Point3D
from hand_control.motion_recognizer import SwipeRecognizer
from hand_control.pipeline import HandPipeline
from hand_control.protocol import snapshot_from_payload, snapshot_to_payload
from hand_control.runtime import HandednessStabilizer
from hand_control.worker import HandControlWorker
from tests.test_gesture_recognizer import make_hand
from tests.test_hand_controller import snapshot

FPS = 30
FIVE = ("thumb", "index", "middle", "ring", "pinky")
POSES = {
    Gesture.OPEN_PALM: dict(extended=FIVE),
    Gesture.FIST: {},
    Gesture.POINT: dict(extended=("index",)),
    Gesture.PEACE: dict(extended=("index", "middle")),
    Gesture.TWO_FINGER_CURSOR: dict(extended=("index", "middle"), joined=True),
    Gesture.PINCH: dict(pinch=True),
    Gesture.THUMBS_UP: dict(extended=("thumb",)),
    Gesture.FOUR_FINGERS: dict(extended=("index", "middle", "ring", "pinky")),
}


def pose(gesture, x=0.5, y=0.5, side="Right", scale=0.5):
    """A small synthetic hand whose palm centre is at (x, y)."""
    base = make_hand(**POSES[gesture])
    points = tuple(
        Point3D(x + (p.x - 0.5) * scale, y + (p.y - 0.674) * scale, 0.0)
        for p in base.points
    )
    return HandLandmarks(points, side, 0.95)


def result(*hands):
    return SimpleNamespace(
        hand_landmarks=[hand.points for hand in hands],
        handedness=[
            [SimpleNamespace(category_name=h.handedness, score=h.handedness_score)]
            for h in hands
        ],
    )


class Clock:
    """Feed a pipeline frames at a fixed rate."""

    def __init__(self):
        self.pipeline = HandPipeline()
        self.now = 0.0
        self.frames = []

    def feed(self, seconds, make):
        count = max(1, round(seconds * FPS))
        for index in range(count):
            progress = (index + 1) / count
            self.frames.append(
                self.pipeline.process(result(*make(progress)), now=self.now)
            )
            self.now += 1 / FPS
        return self.frames[-1]

    def hold(self, seconds, *hands):
        return self.feed(seconds, lambda _: hands)

    def motion(self):
        return [e for f in self.frames for e in f.motion_events]

    def pair(self):
        return [e for f in self.frames for e in f.two_hand_events]


def two_open(half_gap, scale=0.5):
    return (
        pose(Gesture.OPEN_PALM, 0.5 - half_gap, side="Left", scale=scale),
        pose(Gesture.OPEN_PALM, 0.5 + half_gap, side="Right", scale=scale),
    )


class GesturePipelineTests(unittest.TestCase):
    def test_every_supported_gesture(self):
        for gesture in POSES:
            with self.subTest(gesture=gesture):
                frame = Clock().hold(0.2, pose(gesture))
                self.assertIs(frame.detections[0].gesture, gesture)

    def test_single_noisy_frame_does_not_drop_a_gesture(self):
        clock = Clock()
        clock.hold(0.2, pose(Gesture.OPEN_PALM))
        frame = clock.hold(1 / FPS, pose(Gesture.FOUR_FINGERS))
        self.assertIs(frame.detections[0].gesture, Gesture.OPEN_PALM)

    def test_sustained_change_is_followed(self):
        clock = Clock()
        clock.hold(0.2, pose(Gesture.OPEN_PALM))
        frame = clock.hold(0.2, pose(Gesture.FIST))
        self.assertIs(frame.detections[0].gesture, Gesture.FIST)

    def test_folded_straight_thumb_is_four_fingers(self):
        points = list(make_hand(extended=FIVE).points)
        points[3] = Point3D(0.43, 0.60, 0.0)
        points[4] = Point3D(0.48, 0.57, 0.0)
        found = GestureRecognizer().recognize(HandLandmarks(tuple(points), "Right", 1))
        self.assertIs(found.gesture, Gesture.FOUR_FINGERS)

    def test_fist_with_thumb_on_folded_index_is_not_pinch(self):
        points = list(make_hand().points)
        points[4] = Point3D(points[8].x, points[8].y, 0.0)
        found = GestureRecognizer().recognize(HandLandmarks(tuple(points), "Right", 1))
        self.assertIs(found.gesture, Gesture.FIST)

    def test_hand_mostly_outside_frame_is_unknown(self):
        frame = Clock().hold(0.2, pose(Gesture.OPEN_PALM, x=1.05))
        self.assertIs(frame.detections[0].gesture, Gesture.UNKNOWN)

    def test_tracking_loss_clears_everything(self):
        clock = Clock()
        clock.hold(0.3, pose(Gesture.TWO_FINGER_CURSOR))
        frame = clock.hold(1 / FPS)
        self.assertEqual(frame.detections, ())
        self.assertIsNone(frame.pointer_position)

    def test_pointer_is_frozen_during_a_noisy_frame(self):
        clock = Clock()
        before = clock.hold(0.2, pose(Gesture.TWO_FINGER_CURSOR, x=0.4))
        noisy = clock.hold(1 / FPS, pose(Gesture.FIST, x=0.6))
        self.assertEqual(noisy.pointer_position, before.pointer_position)


class HandednessTests(unittest.TestCase):
    def test_label_flicker_is_ignored(self):
        stabilizer = HandednessStabilizer(switch_frames=5)
        stabilizer.update([pose(Gesture.FIST)])
        for _ in range(4):
            hand = stabilizer.update([pose(Gesture.FIST, side="Left")])[0]
            self.assertEqual(hand.handedness, "Right")
        hand = stabilizer.update([pose(Gesture.FIST, side="Left")])[0]
        self.assertEqual(hand.handedness, "Left")

    def test_two_hands_never_share_a_label(self):
        hands = HandednessStabilizer().update(
            [pose(Gesture.FIST, x=0.25), pose(Gesture.FIST, x=0.75)]
        )
        self.assertEqual({h.handedness for h in hands}, {"Left", "Right"})

    def test_duplicate_detection_of_one_hand_is_dropped(self):
        hands = HandednessStabilizer().update(
            [pose(Gesture.FIST), pose(Gesture.FIST, x=0.505, side="Left")]
        )
        self.assertEqual(len(hands), 1)


class ActivationPipelineTests(unittest.TestCase):
    def activate(self):
        clock = Clock()
        clock.hold(2.2, pose(Gesture.PEACE))
        self.assertTrue(clock.frames[-1].activation.active)
        return clock

    def test_activates_once_and_stays(self):
        clock = self.activate()
        clock.hold(3.0, pose(Gesture.PEACE))
        events = [f.activation.event for f in clock.frames if f.activation.event]
        self.assertEqual(events, ["activated"])

    def test_short_peace_does_not_activate(self):
        frame = Clock().hold(1.8, pose(Gesture.PEACE))
        self.assertFalse(frame.activation.active)

    def test_noisy_frame_does_not_restart_the_hold(self):
        clock = Clock()
        clock.hold(1.0, pose(Gesture.PEACE))
        clock.hold(1 / FPS, pose(Gesture.FIST))
        self.assertTrue(clock.hold(1.2, pose(Gesture.PEACE)).activation.active)

    def test_stalled_frames_do_not_count_as_holding(self):
        clock = Clock()
        clock.hold(0.3, pose(Gesture.PEACE))
        clock.now += 3.0
        self.assertFalse(clock.hold(1 / FPS, pose(Gesture.PEACE)).activation.active)

    def test_fist_deactivates_only_after_two_seconds(self):
        clock = self.activate()
        clock.hold(1.0, pose(Gesture.POINT))
        self.assertTrue(clock.hold(1.8, pose(Gesture.FIST)).activation.active)
        self.assertFalse(clock.hold(0.4, pose(Gesture.FIST)).activation.active)

    def test_right_hand_loss_deactivates_even_after_a_stall(self):
        clock = self.activate()
        clock.hold(1 / FPS)
        clock.now += 6.0
        frame = clock.hold(1 / FPS, pose(Gesture.POINT))
        self.assertFalse(frame.activation.active)
        self.assertEqual(frame.activation.event, "tracking_lost")


class SwipePipelineTests(unittest.TestCase):
    PATHS = {
        # The raw camera image is not mirrored: image-right is the user's left.
        "swipe_left": ((0.3, 0.5), (0.7, 0.5)),
        "swipe_right": ((0.7, 0.5), (0.3, 0.5)),
        "swipe_up": ((0.5, 0.7), (0.5, 0.35)),
        "swipe_down": ((0.5, 0.35), (0.5, 0.7)),
    }

    def swipe(self, path, gesture=Gesture.OPEN_PALM, seconds=0.3):
        (x0, y0), (x1, y1) = path
        clock = Clock()
        clock.hold(1.0, pose(gesture, x0, y0))
        clock.feed(seconds, lambda p: (
            pose(gesture, x0 + (x1 - x0) * p, y0 + (y1 - y0) * p),
        ))
        clock.hold(1.0, pose(gesture, x1, y1))
        return clock

    def test_each_direction_fires_exactly_once(self):
        for name, path in self.PATHS.items():
            with self.subTest(name=name):
                self.assertEqual(self.swipe(path).motion(), [name])

    def test_long_continuous_movement_fires_once(self):
        clock = self.swipe(((0.15, 0.5), (0.85, 0.5)), seconds=0.9)
        self.assertEqual(clock.motion(), ["swipe_left"])

    def test_mirrored_frames_keep_user_directions_and_cursor(self):
        clock = Clock()
        clock.pipeline = HandPipeline(mirrored=True)
        clock.hold(1.0, pose(Gesture.OPEN_PALM, 0.3))
        clock.feed(0.3, lambda p: (pose(Gesture.OPEN_PALM, 0.3 + 0.4 * p),))
        self.assertEqual(clock.motion(), ["swipe_right"])
        raw = Clock().hold(0.2, pose(Gesture.TWO_FINGER_CURSOR, 0.3))
        flipped = Clock()
        flipped.pipeline = HandPipeline(mirrored=True)
        mirrored = flipped.hold(0.2, pose(Gesture.TWO_FINGER_CURSOR, 0.3))
        self.assertAlmostEqual(
            mirrored.pointer_position[0], 1.0 - raw.pointer_position[0]
        )

    def test_slow_drift_and_jitter_are_ignored(self):
        self.assertEqual(
            self.swipe(self.PATHS["swipe_right"], seconds=2.5).motion(), []
        )
        clock = Clock()
        clock.feed(2.0, lambda p: (
            pose(Gesture.OPEN_PALM, 0.5 + 0.02 * (int(p * 60) % 2)),
        ))
        self.assertEqual(clock.motion(), [])

    def test_cursor_and_pinch_movement_never_swipe(self):
        for gesture in (Gesture.TWO_FINGER_CURSOR, Gesture.PINCH, Gesture.POINT):
            with self.subTest(gesture=gesture):
                clock = self.swipe(self.PATHS["swipe_right"], gesture)
                self.assertEqual(clock.motion(), [])

    def test_hand_entering_the_frame_is_not_a_swipe(self):
        clock = Clock()
        clock.feed(0.2, lambda p: (pose(Gesture.OPEN_PALM, 0.2 + 0.4 * p),))
        clock.hold(1.0, pose(Gesture.OPEN_PALM, 0.6))
        self.assertEqual(clock.motion(), [])

    def test_interrupted_trajectory_is_discarded(self):
        recognizer = SwipeRecognizer()
        recognizer.update(pose(Gesture.OPEN_PALM, 0.3), now=0.0)
        self.assertIsNone(
            recognizer.update(pose(Gesture.OPEN_PALM, 0.7), now=0.4)
        )


class TwoHandPipelineTests(unittest.TestCase):
    def move(self, start, end, seconds=0.4, clock=None):
        clock = clock or Clock()
        clock.hold(0.3, *two_open(start))
        clock.feed(seconds, lambda p: two_open(start + (end - start) * p))
        clock.hold(1.2, *two_open(end))
        return clock

    def zooms(self, clock):
        return [e for e in clock.pair() if e.startswith("zoom")]

    def test_still_open_palms_emit_once_and_nothing_else(self):
        clock = Clock()
        clock.hold(3.0, *two_open(0.2))
        self.assertEqual(clock.pair(), ["two_hands_open"])
        self.assertEqual(clock.motion(), [])

    def test_one_open_palm_never_emits(self):
        clock = Clock()
        clock.hold(2.0, pose(Gesture.OPEN_PALM))
        self.assertEqual(clock.pair(), [])

    def test_zoom_in_and_out_emit_once_without_swipes(self):
        for start, end, name in ((0.13, 0.33, "zoom_in"), (0.33, 0.13, "zoom_out")):
            with self.subTest(name=name):
                clock = self.move(start, end)
                self.assertEqual(self.zooms(clock), [name])
                self.assertEqual(clock.motion(), [])

    def test_long_movement_is_one_event(self):
        self.assertEqual(self.zooms(self.move(0.12, 0.38, seconds=1.5)), ["zoom_in"])

    def test_second_zoom_after_a_pause(self):
        clock = self.move(0.13, 0.25)
        self.move(0.25, 0.37, clock=clock)
        self.assertEqual(self.zooms(clock), ["zoom_in", "zoom_in"])

    def test_small_random_movement_is_ignored(self):
        clock = Clock()
        clock.feed(3.0, lambda p: two_open(0.2 + 0.015 * (int(p * 90) % 3 - 1)))
        self.assertEqual(self.zooms(clock), [])

    def test_moving_both_hands_towards_camera_is_not_a_zoom(self):
        clock = Clock()
        clock.hold(0.3, *two_open(0.18))
        clock.feed(0.4, lambda p: two_open(0.18 * (1 + 0.6 * p), 0.5 * (1 + 0.6 * p)))
        self.assertEqual(self.zooms(clock), [])

    def test_moving_closed_hands_then_opening_does_not_zoom(self):
        clock = Clock()
        clock.hold(0.3, pose(Gesture.FIST, 0.37, side="Left"),
                   pose(Gesture.FIST, 0.63))
        clock.hold(0.3, *two_open(0.33))
        self.assertEqual(self.zooms(clock), [])

    def test_losing_a_hand_or_changing_pose_resets(self):
        interruptions = {
            "one hand": (two_open(0.13)[0],),
            "both hands": (),
            "fist": (two_open(0.13)[0], pose(Gesture.FIST, 0.63)),
        }
        for name, hands in interruptions.items():
            with self.subTest(name=name):
                clock = Clock()
                clock.hold(0.3, *two_open(0.13))
                clock.hold(0.2, *hands)
                clock.hold(0.3, *two_open(0.33))
                self.assertEqual(self.zooms(clock), [])


class Camera:
    def __init__(self, reads):
        self.reads = iter(reads)
        self.released = False

    def read(self):
        return next(self.reads, False), object()

    def release(self):
        self.released = True


class Tracker:
    def __init__(self, detect=lambda frame: None):
        self.detect = detect
        self.closed = False

    def close(self):
        self.closed = True


class WorkerTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(config, "CAMERA_RETRY_SECONDS", 0.001)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_worker(self, camera, tracker, listener=None):
        worker = HandControlWorker(
            camera_factory=lambda: camera, tracker_factory=lambda: tracker,
            frame_listener=listener,
        )
        worker.start()
        worker._thread.join(2.0)
        self.assertFalse(worker.is_running)
        self.assertTrue(camera.released)
        self.assertTrue(tracker.closed)
        return worker

    def test_recovers_from_a_short_read_glitch(self):
        seen = []

        def listener(frame, pairs, snapshot):
            seen.append(snapshot)
            return len(seen) == 2       # stop after the frame following the glitch

        self.run_worker(
            Camera([True, False, False, True]), Tracker(), listener,
        )
        self.assertEqual(len(seen), 2)
        self.assertIsNone(seen[-1].error)

    def test_disconnected_camera_is_reopened(self):
        lost, back = Camera([True]), Camera([True])
        opens = iter([lost, RuntimeError("still unplugged"), back])

        def factory():
            item = next(opens)
            if isinstance(item, Exception):
                raise item
            return item

        seen = []

        def listener(frame, pairs, snapshot):
            seen.append(snapshot)
            return len(seen) == 2       # the first frame from the new camera

        with mock.patch.object(config, "CAMERA_REOPEN_SECONDS", 0.001):
            worker = HandControlWorker(
                camera_factory=factory, tracker_factory=Tracker,
                frame_listener=listener,
            )
            worker.start()
            worker._thread.join(2.0)
        self.assertFalse(worker.is_running)
        self.assertEqual(len(seen), 2)
        self.assertTrue(lost.released and back.released)
        self.assertIsNone(seen[-1].error)
        self.assertFalse(seen[-1].activation.active)

    def test_stop_while_waiting_for_the_camera(self):
        opens = iter([Camera([True])])

        def factory():
            camera = next(opens, None)
            if camera is None:
                raise RuntimeError("still unplugged")
            return camera

        tracker = Tracker()
        with mock.patch.object(config, "CAMERA_REOPEN_SECONDS", 0.001):
            worker = HandControlWorker(
                camera_factory=factory, tracker_factory=lambda: tracker)
            worker.start()
            deadline = time.monotonic() + 2.0
            while ("disconnected" not in (worker.snapshot.error or "")
                   and time.monotonic() < deadline):
                time.sleep(0.005)
            self.assertIn("disconnected", worker.snapshot.error)
            self.assertTrue(worker.is_running)
            self.assertTrue(worker.stop(timeout=2.0))
        self.assertTrue(tracker.closed)
        self.assertFalse(worker.snapshot.running)

    def test_processing_exception_cleans_up(self):
        def explode(frame):
            raise ValueError("boom")

        worker = self.run_worker(Camera([True]), Tracker(explode))
        self.assertEqual(worker.snapshot.error, "ValueError: boom")

    def test_restart(self):
        worker = HandControlWorker(
            camera_factory=lambda: Camera([True]), tracker_factory=Tracker
        )
        for _ in range(2):
            worker.start()
            self.assertTrue(worker.stop(timeout=2.0))
            self.assertFalse(worker.snapshot.running)

    def test_skipped_frames_keep_each_event_exactly_once(self):
        worker = HandControlWorker(camera_factory=lambda: None)
        idle = worker._idle_snapshot(running=True)
        from dataclasses import replace
        worker._publish(replace(idle, two_hand_events=("zoom_in",)))
        worker._publish(replace(idle, motion_events=("swipe_up",)))
        merged = worker.next_snapshot(timeout=0)
        self.assertEqual(merged.two_hand_events, ("zoom_in",))
        self.assertEqual(merged.motion_events, ("swipe_up",))
        self.assertIsNone(worker.next_snapshot(timeout=0))

    def test_process_stops_when_parent_pipe_closes(self):
        stopped = threading.Event()
        fake = SimpleNamespace(stop=lambda timeout: stopped.set())
        with mock.patch("sys.stdin", io.StringIO("")):
            worker_process._listen_for_stop(fake)
        self.assertTrue(stopped.is_set())

    def test_camera_lock_is_exclusive(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "camera.lock"
            first, second = CameraLock(path), CameraLock(path)
            first.acquire()
            with self.assertRaises(RuntimeError):
                second.acquire()
            first.release()
            second.acquire()
            second.release()


class CursorSafetyTests(unittest.TestCase):
    def setUp(self):
        self.controller = HandControlController(desktop=SimpleNamespace())

    def queued(self):
        return [item[0] for item in list(self.controller._queue.queue)]

    def test_dead_zone_ignores_tiny_movement(self):
        first = snapshot(Gesture.TWO_FINGER_CURSOR, pointer=(0.5, 0.5))
        self.controller.update(first, now=0.0)
        before = self.controller._latest_move
        self.controller.update(
            snapshot(Gesture.TWO_FINGER_CURSOR, pointer=(0.5005, 0.5)), now=0.03
        )
        self.assertEqual(self.controller._latest_move, before)

    def test_held_pinch_and_tracking_loss_never_repeat_a_click(self):
        self.controller.update(snapshot(Gesture.TWO_FINGER_CURSOR), now=0.0)
        for frame in range(5):
            self.controller.update(snapshot(Gesture.PINCH), now=0.1 + frame / 30)
        self.controller.update(snapshot(None), now=0.5)
        self.assertIsNone(self.controller._latest_move)
        self.controller.update(snapshot(Gesture.PINCH), now=0.6)
        self.assertEqual(self.queued(), ["click"])


class ProtocolAndLibraryTests(unittest.TestCase):
    def test_sequence_round_trip_and_tolerant_decoding(self):
        worker = HandControlWorker(camera_factory=lambda: None)
        worker._publish(worker._idle_snapshot(running=True))
        payload = json.loads(json.dumps(snapshot_to_payload(worker.snapshot)))
        self.assertEqual(snapshot_from_payload(payload).sequence, 1)
        old = {"detections": [{"gesture": "future_pose"}], "motion_events": None}
        restored = snapshot_from_payload(old)
        self.assertIs(restored.detections[0].gesture, Gesture.UNKNOWN)
        self.assertEqual((restored.motion_events, restored.sequence), ((), 0))

    def test_snapshot_details_are_read_only(self):
        frame = Clock().hold(0.2, pose(Gesture.FIST))
        with self.assertRaises(TypeError):
            frame.detections[0].details["thumb"] = True

    def test_corrupt_gesture_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gestures.json"
            path.write_text("{broken", encoding="utf-8")
            with self.assertRaises(ValueError):
                GestureLibrary(path).add("New", "E-S", "scroll_up")
            self.assertEqual(path.read_text(encoding="utf-8"), "{broken")

    def test_unrecognised_profiles_survive_a_save(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gestures.json"
            other = {"name": "Later", "sequence": "N", "action_id": "future"}
            path.write_text(json.dumps({"gestures": [other]}), encoding="utf-8")
            GestureLibrary(path).add("New", "E-S", "scroll_up")
            self.assertIn(other, json.loads(path.read_text())["gestures"])


if __name__ == "__main__":
    unittest.main()
