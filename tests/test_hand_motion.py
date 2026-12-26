"""Phase 2: cursor stability, tracking recovery, scrolling, protection, latency."""
import io
import json
import math
import random
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path

from hand_control.activation import ActivationStatus
from hand_control.filters import OneEuroFilter2D
from hand_control.gesture_recognizer import Gesture, GestureDetection
from hand_control.latest_frame import LatestFrameCamera
from hand_control.protocol import snapshot_from_payload, snapshot_to_payload
from hand_control.runtime import HandednessStabilizer
from hand_control.service import HandControlService, LatestSnapshot
from hand_control.settings import HandSettings, load_settings
from tests.hand_fakes import Rig, snap
from tests.test_gesture_recognizer import make_hand

CURSOR = "two_finger_cursor"
SMOOTH = dict(movement_smoothing=0.5, movement_deadzone=0.002)


def cursor_x(rig):
    return [item[1] for item in rig.desktop.calls("move_cursor")]


def wheel(rig):
    return [item[1] for item in rig.desktop.calls("wheel")]


def scrolling(x=0.1, y=0.6, **settings):
    rig = Rig(**settings)
    rig.feed(("Right", "point", x, y), times=7)
    return rig


class CursorTests(unittest.TestCase):
    def test_stationary_noise_barely_moves_the_cursor(self):
        rig, noise = Rig(**SMOOTH), random.Random(1)
        for _ in range(150):
            rig.feed(("Right", CURSOR, 0.5 + noise.gauss(0, 0.002), 0.5))
        settled = cursor_x(rig)[-60:]
        self.assertLess(max(settled, default=0) - min(settled, default=0), 8)   # raw: ~16 px

    def test_slow_movement_is_monotonic_and_keeps_up(self):
        rig = Rig(**SMOOTH)
        for i in range(120):
            rig.feed(("Right", CURSOR, 0.3 + i * 0.001, 0.5))
        xs = cursor_x(rig)
        self.assertEqual(xs, sorted(xs))
        self.assertLess(abs(xs[-1] - (0.3 + 119 * 0.001) * 1599), 30)

    def test_fast_movement_has_little_lag(self):
        rig = Rig(**SMOOTH)
        for i in range(15):
            rig.feed(("Right", CURSOR, 0.1 + i * 0.05, 0.5))
        self.assertLess(0.8 * 1599 - cursor_x(rig)[-1], 0.03 * 1599)

    def test_diagonal_motion_stays_straight(self):
        smooth = OneEuroFilter2D(1.5, 15.0)
        for i in range(30):
            x, y = smooth((0.1 + i * 0.02, 0.1 + i * 0.01), 1 / 30)
            self.assertAlmostEqual(y - 0.1, (x - 0.1) / 2)

    def test_single_wild_frame_is_ignored(self):
        rig = Rig()
        rig.feed(("Right", CURSOR, 0.3, 0.5), times=3)
        rig.feed(("Right", CURSOR, 0.9, 0.5))
        rig.feed(("Right", CURSOR, 0.3, 0.5))
        self.assertEqual(len(rig.desktop.calls("move_cursor")), 1)

    def test_confirmed_jump_is_followed(self):
        rig = Rig()
        rig.feed(("Right", CURSOR, 0.3, 0.5))
        rig.feed(("Right", CURSOR, 0.9, 0.5), times=2)
        self.assertEqual(cursor_x(rig)[-1], round(0.9 * 1599))

    def test_screen_edges_are_reachable_despite_the_dead_zone(self):
        rig = Rig(movement_deadzone=0.02)
        for x in (0.95, 0.995, 1.0):
            rig.feed(("Right", CURSOR, x, 1.0))
        self.assertEqual(rig.desktop.calls("move_cursor")[-1][1:], (1599, 999))

    def test_smoothed_cursor_stays_stable_at_the_top_edge(self):
        rig = Rig(**SMOOTH)
        rig.feed(("Right", CURSOR, 0.5, 0.5), times=10)
        for y in (0.45, 0.40, 0.35, 0.30, 0.25, 0.20, 0.15, 0.10, 0.05, 0.0):
            rig.feed(("Right", CURSOR, 0.5, y), times=5)
        rig.feed(("Right", CURSOR, 0.5, 0.0), times=120)
        moves = rig.desktop.calls("move_cursor")
        self.assertEqual(moves[-1][2], 0)
        before = len(moves)
        noise = random.Random(3)
        for _ in range(60):
            y = max(0.0, noise.gauss(0.0, 0.001))
            rig.feed(("Right", CURSOR, 0.5, y))
        edge_moves = rig.desktop.calls("move_cursor")[before:]
        self.assertTrue(all(item[2] == 0 for item in edge_moves))

    def test_dead_zone_has_no_release_jump(self):
        rig = Rig(movement_deadzone=0.02)             # 20 px
        rig.feed(("Right", CURSOR, 0.5, 0.5))
        start = cursor_x(rig)[-1]
        rig.feed(("Right", CURSOR, 0.5 + 22 / 1599, 0.5))
        self.assertLessEqual(cursor_x(rig)[-1] - start, 3)

    def test_filter_reset(self):
        smooth = OneEuroFilter2D(1.0, 15.0)
        smooth((0.1, 0.1), 1 / 30)
        smooth.reset()
        self.assertEqual(smooth((0.8, 0.7), 1 / 30), (0.8, 0.7))

    def test_capture_timestamp_survives_the_pipe(self):
        original = replace(snap(), timestamp=12.5, diamond_points=((0.45, 0.4), (0.5, 0.3), (0.55, 0.4), (0.5, 0.5)))
        payload = json.loads(json.dumps(snapshot_to_payload(original)))
        restored = snapshot_from_payload(payload)
        self.assertEqual(restored.timestamp, 12.5)
        self.assertEqual(restored.diamond_points, original.diamond_points)
        del payload["timestamp"]
        self.assertIsNone(snapshot_from_payload(payload).timestamp)


class RecoveryTests(unittest.TestCase):
    def test_brief_loss_does_not_jerk_the_cursor(self):
        rig = Rig(**SMOOTH)
        rig.feed(("Right", CURSOR, 0.5, 0.5), times=10)
        before = cursor_x(rig)[-1]
        rig.feed(times=3)
        rig.feed(("Right", CURSOR, 0.53, 0.5))
        self.assertLess(cursor_x(rig)[-1] - before, 0.03 * 1599)

    def test_pending_pinch_released_out_of_sight_does_not_click(self):
        rig = Rig(release_confirm_frames=2)
        rig.feed(("Right", "pinch", 0.1, 0.6))
        rig.feed(times=2)
        rig.feed(("Right", "unknown", 0.1, 0.6))
        rig.feed(("Right", "open_palm", 0.1, 0.6), times=5)
        self.assertEqual(rig.desktop.calls("button"), [])

    def test_pending_pinch_that_resumes_still_clicks_once(self):
        rig = Rig()
        rig.feed(("Right", "pinch", 0.1, 0.6))
        rig.feed(times=2)
        rig.feed(("Right", "unknown", 0.1, 0.6))
        rig.feed(("Right", "pinch", 0.1, 0.6))
        rig.feed(("Right", "open_palm", 0.1, 0.6))
        self.assertEqual(len(rig.desktop.calls("button")), 2)

    def test_pending_pinch_returning_displaced_does_not_drag(self):
        rig = Rig()
        rig.feed(("Right", "pinch", 0.1, 0.6))
        rig.feed(times=2)
        rig.feed(("Right", "pinch", 0.135, 0.6), times=3)
        self.assertEqual(rig.desktop.calls("button"), [])

    def test_held_pose_after_long_loss_must_be_dropped_first(self):
        for pose in ("pinch", "point", "three_fingers"):
            rig = Rig(tracking_grace_frames=1)
            rig.feed(("Right", pose, 0.1, 0.6))
            rig.feed(times=3)
            count = len(rig.desktop.log)
            rig.feed(("Right", pose, 0.1, 0.6), times=40)
            self.assertEqual(len(rig.desktop.log), count, pose)
            self.assertEqual(rig.d.interactions, {}, pose)

    def test_pinch_works_again_after_relaxing_from_a_loss(self):
        for relaxed in ("unknown", "point", "open_palm"):
            rig = Rig(release_confirm_frames=2, grab_confirm_frames=2)
            rig.feed(("Right", "pinch", 0.1, 0.6), times=5)
            rig.feed(times=12)
            rig.feed(("Right", "pinch", 0.1, 0.6), times=3)
            clicks = len(rig.desktop.calls("button"))
            rig.feed(("Right", relaxed, 0.1, 0.6), times=5)
            rig.feed(("Right", "pinch", 0.1, 0.6), times=5)
            rig.feed(("Right", "open_palm", 0.1, 0.6), times=4)
            self.assertEqual(len(rig.desktop.calls("button")) - clicks, 2, relaxed)

    def test_unrecognised_frame_does_not_rearm_a_cancelled_hand(self):
        rig = Rig()
        rig.feed(("Right", "pinch", 0.1, 0.6))
        rig.d.cancel_all("test")
        rig.feed(("Right", "unknown", 0.1, 0.6))
        rig.feed(("Right", "pinch", 0.1, 0.6), times=3)
        self.assertEqual(rig.d.interactions, {})
        rig.feed(("Right", "open_palm", 0.1, 0.6))
        rig.feed(("Right", "pinch", 0.1, 0.6))
        self.assertIn("Right", rig.d.interactions)

    def test_relabelled_hand_cannot_act_in_the_same_place(self):
        rig = Rig()
        rig.feed(("Right", "pinch", 0.1, 0.6))
        rig.feed(("Left", "pinch", 0.1, 0.6), times=5)
        self.assertNotIn("Left", rig.d.interactions)

    def test_brief_dropout_keeps_the_hand_label(self):
        tracker = HandednessStabilizer(5, 0.25, memory_frames=6)
        right = make_hand()
        self.assertEqual(tracker.update([right])[0].handedness, "Right")
        tracker.update([])
        tracker.update([])
        flipped = replace(right, handedness="Left")
        self.assertEqual(tracker.update([flipped])[0].handedness, "Right")
        for _ in range(7):
            tracker.update([])
        self.assertEqual(tracker.update([flipped])[0].handedness, "Left")

    def test_each_hand_keeps_its_own_interaction_through_a_dropout(self):
        rig = Rig(windows=False)
        rig.feed(("Right", "pinch", 0.5, 0.3), ("Left", "open_palm", 0.1, 0.6))
        rig.feed(("Left", "two_finger_cursor", 0.1, 0.6))
        state = rig.feed(("Right", "pinch", 0.5, 0.3), ("Left", "open_palm", 0.1, 0.6))
        self.assertEqual(state["held_by"], {"Right": "p1"})


class ScrollTests(unittest.TestCase):
    def test_vertical_and_natural_setting(self):
        for natural, sign in ((True, 1), (False, -1)):
            rig = scrolling(scroll_natural=natural)
            rig.feed(("Right", "point", 0.1, 0.665))
            self.assertEqual(wheel(rig), [3 * sign])

    def test_horizontal(self):
        rig = scrolling()
        rig.feed(("Right", "point", 0.14, 0.6))
        self.assertEqual(wheel(rig), [-3])
        self.assertEqual(rig.desktop.calls("wheel")[0][1], -3)

    def test_scroll_starts_after_less_hand_travel(self):
        rig = scrolling()
        rig.feed(("Right", "point", 0.1, 0.62))
        self.assertEqual(wheel(rig), [1])

    def test_sensitivity_changes_distance_per_notch(self):
        counts = []
        for sensitivity in (0.5, 2.0):
            rig = scrolling(scroll_sensitivity=sensitivity)
            rig.feed(("Right", "point", 0.1, 0.665))
            counts.append(sum(wheel(rig)))
        self.assertEqual(counts, [1, 3])

    def test_stationary_noisy_hand_does_not_scroll(self):
        rig, noise = scrolling(**SMOOTH), random.Random(2)
        for _ in range(150):
            rig.feed(("Right", "point", 0.1 + noise.gauss(0, 0.003),
                      0.6 + noise.gauss(0, 0.003)))
        self.assertEqual(wheel(rig), [])

    def test_no_burst_after_a_large_movement(self):
        rig = scrolling()
        rig.feed(("Right", "point", 0.1, 0.78))
        self.assertEqual(wheel(rig), [3])
        rig.feed(("Right", "point", 0.1, 0.78), times=10)
        self.assertEqual(wheel(rig), [3])

    def test_reversal_is_immediate_after_one_step(self):
        rig = scrolling()
        rig.feed(("Right", "point", 0.1, 0.665))
        rig.feed(("Right", "point", 0.1, 0.63))
        self.assertEqual(wheel(rig), [3, -1])

    def test_turning_changes_axis(self):
        rig = scrolling()
        rig.feed(("Right", "point", 0.1, 0.665))
        for x in (0.13, 0.16, 0.19):
            rig.feed(("Right", "point", x, 0.665))
        self.assertEqual(wheel(rig)[0], 3)
        self.assertTrue(any(amount < 0 for amount in wheel(rig)))      # now horizontal
        self.assertEqual(rig.d.interactions["Right"].scroll_axis, "x")

    def test_misread_pose_does_not_add_scroll_travel(self):
        rig = scrolling(release_confirm_frames=3)
        rig.feed(("Right", "unknown", 0.1, 0.75))
        rig.feed(("Right", "point", 0.1, 0.75))
        self.assertEqual(wheel(rig), [])

    def test_point_must_be_held_briefly_before_it_scrolls(self):
        rig = Rig()
        rig.feed(("Right", CURSOR, 0.1, 0.6), times=3)
        rig.feed(("Right", "point", 0.1, 0.6), times=4)
        self.assertEqual(rig.d.interactions, {})
        rig.feed(("Right", "point", 0.1, 0.6), times=2)
        self.assertEqual(rig.d.interactions["Right"].kind, "scroll")

    def test_quick_scroll_from_the_cursor_keeps_its_travel(self):
        rig = Rig()
        rig.feed(("Right", CURSOR, 0.1, 0.6), times=5)
        rig.feed(("Right", "point", 0.1, 0.6), times=4)
        rig.feed(("Right", "point", 0.1, 0.7), times=3)
        self.assertEqual(wheel(rig), [3])

    def test_passing_through_point_into_a_pinch_does_not_scroll(self):
        rig = Rig(release_confirm_frames=2)
        rig.feed(("Right", "open_palm", 0.1, 0.6), times=4)
        rig.feed(("Right", "point", 0.1, 0.6), times=3)
        rig.feed(("Right", "point", 0.1, 0.67), times=2)
        rig.feed(("Right", "pinch", 0.1, 0.67), times=5)
        self.assertEqual(wheel(rig), [])

    def test_no_scroll_just_after_a_pinch(self):
        rig = Rig(release_confirm_frames=2)
        rig.feed(("Right", "pinch", 0.1, 0.6), times=5)
        rig.feed(("Right", "point", 0.1, 0.6), times=6)
        rig.feed(("Right", "point", 0.1, 0.7), times=10)
        self.assertEqual(wheel(rig), [])
        rig.feed(("Right", "point", 0.1, 0.765))
        self.assertEqual(wheel(rig), [3])          # scrolling works afterwards

    def test_scroll_does_not_steal_the_other_hands_cursor(self):
        rig = Rig()
        rig.feed(("Left", CURSOR, 0.5, 0.9))
        rig.feed(("Left", CURSOR, 0.5, 0.9), ("Right", "point", 0.1, 0.6), times=7)
        moves = len(rig.desktop.calls("move_cursor"))
        rig.feed(("Left", CURSOR, 0.5, 0.9), ("Right", "point", 0.1, 0.67))
        self.assertTrue(wheel(rig))
        self.assertEqual(len(rig.desktop.calls("move_cursor")), moves)


    def test_app_zoom_requires_four_fingertips_in_a_diamond(self):
        rig = Rig()
        diamond = ((0.45, 0.4), (0.5, 0.3), (0.55, 0.4), (0.5, 0.5))

        def frame(left, right, points):
            snapshot = snap(("Left", "unknown", left, 0.5), ("Right", "unknown", right, 0.5))
            detections = tuple(GestureDetection(Gesture.UNKNOWN, side, 0.9,
                {"thumb": True, "index": True, "middle": False, "ring": False, "pinky": False})
                for side in ("Left", "Right"))
            return replace(snapshot, detections=detections, diamond_points=points)

        rig.d.update(frame(0.35, 0.65, diamond), now=0.1)
        self.assertEqual(rig.desktop.calls("keys"), [])
        rig.d.update(frame(0.275, 0.725, diamond), now=0.2)
        self.assertTrue(rig.desktop.calls("keys"))
        self.assertTrue(all(call == ("keys", "ctrl", "shift", "plus") for call in rig.desktop.calls("keys")))
        count = len(rig.desktop.calls("keys"))
        rig.d.update(frame(0.275, 0.725, diamond), now=0.3)
        self.assertEqual(len(rig.desktop.calls("keys")), count)

    def test_breaking_diamond_stops_zoom_and_reforming_sets_new_baseline(self):
        rig = Rig()
        diamond = ((0.45, 0.4), (0.5, 0.3), (0.55, 0.4), (0.5, 0.5))
        broken = ((0.40, 0.50), (0.45, 0.50), (0.55, 0.50), (0.60, 0.50))

        def frame(left, right, points):
            snapshot = snap(("Left", "unknown", left, 0.5), ("Right", "unknown", right, 0.5))
            detections = tuple(GestureDetection(Gesture.UNKNOWN, side, 0.9,
                {"thumb": True, "index": True, "middle": False, "ring": False, "pinky": False})
                for side in ("Left", "Right"))
            return replace(snapshot, detections=detections, diamond_points=points)

        rig.d.update(frame(0.35, 0.65, diamond), now=0.1)
        rig.d.update(frame(0.30, 0.70, broken), now=0.2)
        self.assertEqual(rig.desktop.calls("keys"), [])
        rig.d.update(frame(0.30, 0.70, diamond), now=0.3)
        rig.d.update(frame(0.25, 0.75, diamond), now=0.4)
        self.assertTrue(rig.desktop.calls("keys"))
        self.assertTrue(all(call == ("keys", "ctrl", "shift", "plus") for call in rig.desktop.calls("keys")))

    def test_bringing_hands_closer_zooms_out(self):
        rig = Rig()
        diamond = ((0.45, 0.4), (0.5, 0.3), (0.55, 0.4), (0.5, 0.5))
        def frame(left, right):
            snapshot = snap(("Left", "unknown", left, 0.5), ("Right", "unknown", right, 0.5))
            detections = tuple(GestureDetection(Gesture.UNKNOWN, side, 0.9,
                {"thumb": True, "index": True, "middle": False, "ring": False, "pinky": False})
                for side in ("Left", "Right"))
            return replace(snapshot, detections=detections, diamond_points=diamond)
        rig.d.update(frame(0.35, 0.65), now=0.1)
        rig.d.update(frame(0.40, 0.60), now=0.2)
        self.assertTrue(rig.desktop.calls("keys"))
        self.assertTrue(all(call == ("keys", "ctrl", "minus") for call in rig.desktop.calls("keys")))

    def test_flat_fingertip_quadrilateral_cannot_activate_zoom(self):
        rig = Rig()
        flat = ((0.40, 0.50), (0.45, 0.50), (0.55, 0.50), (0.60, 0.50))
        snapshot = snap(("Left", "unknown", 0.3, 0.5), ("Right", "unknown", 0.7, 0.5))
        detections = tuple(GestureDetection(Gesture.UNKNOWN, side, 0.9,
            {"thumb": True, "index": True, "middle": False, "ring": False, "pinky": False})
            for side in ("Left", "Right"))
        snapshot = replace(snapshot, detections=detections, diamond_points=flat)
        rig.d.update(snapshot, now=0.1)
        self.assertEqual(rig.desktop.calls("keys"), [])

class ProtectionTests(unittest.TestCase):
    def test_flicker_does_not_repeat_a_right_click(self):
        rig = Rig()
        rig.feed(("Right", "three_fingers", 0.1, 0.6), times=30)
        rig.feed(("Right", "unknown", 0.1, 0.6))
        rig.feed(("Right", "three_fingers", 0.1, 0.6), times=30)
        self.assertEqual(len(rig.desktop.calls("right_click")), 1)

    def test_no_right_click_while_the_other_hand_has_the_cursor(self):
        rig = Rig()
        rig.feed(("Left", CURSOR, 0.5, 0.9), ("Right", "three_fingers", 0.1, 0.6), times=30)
        self.assertEqual(rig.desktop.calls("right_click"), [])

    def test_swipe_is_not_repeated_within_the_cooldown(self):
        rig = Rig()
        hand = ("Right", "open_palm", 0.5, 0.5)
        rig.feed(hand, events=("swipe_right",))
        rig.feed(hand, events=("swipe_right",))
        self.assertEqual(len(rig.desktop.calls("keys")), 1)
        rig.feed(hand, times=30)
        rig.feed(hand, events=("swipe_right",))
        self.assertEqual(len(rig.desktop.calls("keys")), 2)

    def test_no_swipe_on_a_suspect_frame(self):
        rig = Rig()
        rig.feed(("Right", "open_palm", 0.2, 0.5))
        rig.feed(("Right", "open_palm", 0.8, 0.5), events=("swipe_right",))
        self.assertEqual(rig.desktop.calls("keys"), [])


class SettingsCompatibilityTests(unittest.TestCase):
    def test_existing_file_loads_with_calibration_intact(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.json"
            path.write_text(json.dumps({
                "left": 0.2, "right": 0.7, "movement_smoothing": 0.8,
                "cursor_sensitivity": 1.5, "scroll_gesture": "peace"}))
            loaded = load_settings(path)
        self.assertEqual(
            (loaded.left, loaded.right, loaded.movement_smoothing,
             loaded.cursor_sensitivity, loaded.scroll_gesture),
            (0.2, 0.7, 0.8, 1.5, "point"))


class SlowCamera:
    def __init__(self):
        self.count, self.released = 0, False

    def read(self):
        time.sleep(0.005)
        self.count += 1
        return True, self.count

    def release(self):
        self.released = True


class LatencyTests(unittest.TestCase):
    def test_camera_hands_over_the_newest_frame(self):
        source = SlowCamera()
        camera = LatestFrameCamera(source)
        try:
            first = camera.read()[1]
            time.sleep(0.1)                  # slow inference
            latest = source.count
            self.assertGreaterEqual(camera.read()[1], latest)
            self.assertGreater(latest, first + 3)
        finally:
            camera.release()
        self.assertTrue(source.released)

    def test_stuck_camera_times_out_instead_of_blocking(self):
        gate = threading.Event()

        class Stuck(SlowCamera):
            def read(self):
                gate.wait(2)
                return False, None

        camera = LatestFrameCamera(Stuck(), read_timeout=0.02)
        self.assertEqual(camera.read(), (False, None))
        gate.set()
        camera.release()

    def test_mailbox_keeps_newest_state_and_every_event(self):
        inbox = LatestSnapshot()
        first = snap(events=("swipe_left",))
        first = replace(first, activation=ActivationStatus(True, "", 0.0, "activated"))
        inbox.put(first)
        inbox.put(replace(snap(), sequence=2))
        latest, closed = inbox.take(0)
        self.assertEqual((latest.sequence, latest.motion_events, latest.activation.event, closed),
                         (2, ("swipe_left",), "activated", False))
        self.assertIsNone(inbox.take(0)[0])

    def test_slow_action_does_not_queue_stale_snapshots(self):
        total = 50
        lines = [json.dumps(snapshot_to_payload(replace(snap(), sequence=i))) + "\n"
                 for i in range(total)]
        drained = threading.Event()

        class Output(io.StringIO):
            def readline(self):
                line = super().readline()
                if not line:
                    drained.set()
                return line

        class Process:
            stdout = Output("".join(lines))

            def poll(self):
                return 0

        class Controller:
            seen = []

            def update(self, snapshot):
                drained.wait(1)              # an action slower than the camera
                self.seen.append(snapshot.sequence)

            def stop(self, timeout=None):
                return True

        service = HandControlService(controller=Controller())
        service._process = Process()
        service._bridge_snapshots()
        self.assertLessEqual(len(Controller.seen), 3)
        self.assertIn(total - 1, Controller.seen)


if __name__ == "__main__":
    unittest.main()
