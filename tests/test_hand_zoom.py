"""Two-hand diamond gesture tests for active-application zoom control."""
import unittest
from dataclasses import replace

from hand_control.windows_backend import VK

from hand_control.gesture_recognizer import Gesture, GestureDetection
from tests.hand_fakes import Rig, snap


DIAMOND_CORNER = {
    "thumb": True, "index": True, "middle": False,
    "ring": False, "pinky": False,
}


def feed(rig, left=(0.35, 0.5), right=(0.65, 0.5), *, diamond=True):
    hands = [("Left", "unknown", *left)]
    if right is not None:
        hands.append(("Right", "unknown", *right))
    snapshot = snap(*hands)
    details = DIAMOND_CORNER if diamond else {}
    detections = tuple(
        GestureDetection(Gesture.UNKNOWN, side, 0.9, details)
        for side, _, _, _ in hands
    )
    diamond_points = (
        ((0.5, 0.35), (0.35, 0.5), (0.5, 0.65), (0.65, 0.5))
        if diamond else ()
    )
    snapshot = replace(
        snapshot, detections=detections, diamond_points=diamond_points
    )
    rig.now += 1 / 30
    return rig.d.update(snapshot, now=rig.now)


class DesktopZoomTests(unittest.TestCase):
    def test_shortcuts_use_standard_application_plus_and_minus_keys(self):
        self.assertEqual((VK["plus"], VK["minus"]), (0xBB, 0xBD))

    def test_moving_hands_apart_zooms_in(self):
        rig = Rig()
        feed(rig)
        feed(rig, (0.34, 0.5), (0.66, 0.5))
        self.assertEqual(rig.desktop.calls("keys"), [("keys", "ctrl", "shift", "plus")])

    def test_moving_hands_closer_zooms_out(self):
        rig = Rig()
        feed(rig)
        feed(rig, (0.36, 0.5), (0.64, 0.5))
        self.assertEqual(rig.desktop.calls("keys"), [("keys", "ctrl", "minus")])

    def test_faster_separation_produces_more_zoom_steps(self):
        rig = Rig()
        feed(rig)
        feed(rig, (0.30, 0.5), (0.70, 0.5))
        self.assertEqual(
            rig.desktop.calls("keys"),
            [("keys", "ctrl", "shift", "plus"), ("keys", "ctrl", "shift", "plus")],
        )

    def test_large_tracking_jump_does_not_zoom(self):
        rig = Rig()
        feed(rig)
        feed(rig, (0.15, 0.5), (0.85, 0.5))
        self.assertEqual(rig.desktop.calls("keys"), [])

    def test_stationary_hands_do_not_repeat_zoom(self):
        rig = Rig()
        feed(rig)
        feed(rig, (0.34, 0.5), (0.66, 0.5))
        for _ in range(20):
            feed(rig, (0.34, 0.5), (0.66, 0.5))
        self.assertEqual(rig.desktop.calls("keys"), [("keys", "ctrl", "shift", "plus")])

    def test_small_movements_accumulate_until_dead_zone_is_crossed(self):
        rig = Rig()
        feed(rig)
        feed(rig, (0.347, 0.5), (0.653, 0.5))
        self.assertEqual(rig.desktop.calls("keys"), [])
        feed(rig, (0.34, 0.5), (0.66, 0.5))
        self.assertEqual(rig.desktop.calls("keys"), [("keys", "ctrl", "shift", "plus")])

    def test_breaking_diamond_stops_zoom(self):
        rig = Rig()
        feed(rig)
        feed(rig, (0.34, 0.5), (0.66, 0.5))
        feed(rig, (0.34, 0.5), (0.66, 0.5), diamond=False)
        feed(rig, (0.36, 0.5), (0.64, 0.5), diamond=False)
        self.assertEqual(rig.desktop.calls("keys"), [("keys", "ctrl", "shift", "plus")])

    def test_both_hands_are_required(self):
        rig = Rig()
        feed(rig, right=None)
        feed(rig, (0.34, 0.5), right=None)
        self.assertEqual(rig.desktop.calls("keys"), [])

    def test_reforming_diamond_establishes_a_new_baseline(self):
        rig = Rig()
        feed(rig)
        feed(rig, diamond=False)
        feed(rig, (0.34, 0.5), (0.66, 0.5))
        self.assertEqual(rig.desktop.calls("keys"), [])
        feed(rig, (0.33, 0.5), (0.67, 0.5))
        self.assertEqual(rig.desktop.calls("keys"), [("keys", "ctrl", "shift", "plus")])


if __name__ == "__main__":
    unittest.main()
