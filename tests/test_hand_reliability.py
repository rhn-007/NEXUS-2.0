"""Phase 3: reliability and accidental-action safeguards (no camera, no desktop)."""
import unittest
from dataclasses import replace

from hand_control.service import LatestSnapshot
from hand_control.settings import HandSettings
from tests.hand_fakes import Rig, snap
from tests.test_hand_zoom import feed as diamond

FINGERS = "two_finger_cursor"
RIGHT = "Right"


def hand(gesture, x=0.6, y=0.6, side=RIGHT):
    return (side, gesture, x, y)


class PointerTests(unittest.TestCase):
    def test_cursor_waits_for_a_confirmed_pose(self):
        rig = Rig(grab_confirm_frames=2)
        rig.feed(hand(FINGERS))
        self.assertEqual(rig.desktop.calls("move_cursor"), [])
        rig.feed(hand(FINGERS))
        self.assertEqual(len(rig.desktop.calls("move_cursor")), 1)

    def test_reentering_hand_does_not_move_the_cursor_on_its_first_frame(self):
        rig = Rig(grab_confirm_frames=2, tracking_grace_frames=2)
        rig.feed(hand(FINGERS, 0.3), times=3)
        rig.feed(times=5)
        before = len(rig.desktop.calls("move_cursor"))
        rig.feed(hand(FINGERS, 0.8))
        self.assertEqual(len(rig.desktop.calls("move_cursor")), before)

    def test_click_repositions_after_the_physical_mouse_moved(self):
        rig = Rig()
        rig.feed(hand(FINGERS), times=2)
        rig.desktop.log.clear()          # the user nudges the real mouse here
        rig.feed(hand("pinch"), times=2)
        rig.feed(hand("unknown"), times=2)
        names = [item[0] for item in rig.desktop.log]
        self.assertLess(names.index("move_cursor"), names.index("button"))
        self.assertEqual(rig.desktop.calls("button"),
                         [("button", True), ("button", False)])

    def test_right_click_repositions_first(self):
        rig = Rig()
        rig.feed(hand(FINGERS), times=2)
        rig.desktop.log.clear()
        rig.feed(hand("three_fingers"), times=30)
        names = [item[0] for item in rig.desktop.log]
        self.assertEqual(names, ["move_cursor", "right_click"])

    def test_default_smoothing_reduces_jitter_and_follows_fast_motion(self):
        for size in ((1600, 1000), (3840, 2160)):
            with self.subTest(size=size):
                defaults = HandSettings()
                rig = Rig(movement_smoothing=defaults.movement_smoothing,
                          movement_deadzone=defaults.movement_deadzone)
                rig.desktop.screens = lambda size=size: ((0, 0, *size), (0, 0, *size))
                xs = []
                for index in range(40):
                    state = rig.feed(hand(FINGERS, 0.5 + (0.002 if index % 2 else -0.002)))
                    xs.append(state["hands"][RIGHT]["x"])
                self.assertLess(max(xs[10:]) - min(xs[10:]), 0.0025)   # input: 0.004
                for step in range(1, 11):
                    state = rig.feed(hand(FINGERS, 0.5 + step * 0.03))
                self.assertAlmostEqual(state["hands"][RIGHT]["x"], 0.8, delta=0.03)


class OneMovementOneActionTests(unittest.TestCase):
    def pinch_then_fist(self):
        rig = Rig()
        rig.feed(hand("pinch"), times=2)
        rig.feed(hand("fist"), times=20)
        return rig

    def test_pinch_closing_into_a_fist_clicks_but_does_not_minimize(self):
        rig = self.pinch_then_fist()
        self.assertEqual(len(rig.desktop.calls("button")), 2)
        self.assertEqual(rig.desktop.calls("minimize"), [])

    def test_fist_works_again_after_relaxing(self):
        rig = self.pinch_then_fist()
        rig.feed(hand("open_palm"), times=4)
        rig.feed(hand("fist"), times=20)
        self.assertEqual(len(rig.desktop.calls("minimize")), 1)

    def test_pinch_into_three_fingers_does_not_also_right_click(self):
        rig = Rig()
        rig.feed(hand("pinch"), times=2)
        rig.feed(hand("three_fingers"), times=30)
        self.assertEqual(rig.desktop.calls("right_click"), [])


class ZoomTransitionTests(unittest.TestCase):
    def both(self, rig, gesture, times):
        for _ in range(times):
            rig.feed(hand(gesture, 0.35, 0.5, "Left"), hand(gesture, 0.65, 0.5))

    def test_leaving_the_diamond_into_a_pinch_does_not_click(self):
        rig = Rig()
        diamond(rig)
        diamond(rig)
        self.both(rig, "pinch", 6)
        self.both(rig, "open_palm", 1)
        self.assertEqual(rig.desktop.calls("button"), [])

    def test_pinch_works_after_the_diamond_is_released(self):
        rig = Rig()
        diamond(rig)
        self.both(rig, "open_palm", 4)
        rig.feed(hand("pinch"), times=2)
        rig.feed(hand("open_palm"), times=2)
        self.assertEqual(len(rig.desktop.calls("button")), 2)

    def test_one_diamond_frame_sets_no_baseline(self):
        rig = Rig(grab_confirm_frames=2)
        diamond(rig)
        diamond(rig, (0.30, 0.5), (0.70, 0.5))
        self.assertEqual(rig.desktop.calls("keys"), [])
        diamond(rig, (0.28, 0.5), (0.72, 0.5))
        self.assertTrue(rig.desktop.calls("keys"))


class StaleEventTests(unittest.TestCase):
    def merged(self, *snapshots):
        inbox = LatestSnapshot()
        for item in snapshots:
            inbox.put(item)
        return inbox.take(0)[0]

    def test_events_are_kept_between_good_frames(self):
        result = self.merged(snap(events=("swipe_left",)), snap())
        self.assertEqual(result.motion_events, ("swipe_left",))

    def test_deactivation_notice_is_not_dropped(self):
        off = snap(active=False)
        off = replace(off, activation=replace(off.activation, event="deactivated"))
        result = self.merged(off, snap(active=False))
        self.assertEqual(result.activation.event, "deactivated")

    def test_events_do_not_survive_an_interruption(self):
        for broken in (snap(error="Camera frame could not be read."),
                       snap(active=False), snap(running=False)):
            with self.subTest(broken=broken):
                result = self.merged(snap(events=("swipe_left",)), broken, snap())
                self.assertEqual(result.motion_events, ())


if __name__ == "__main__":
    unittest.main()
