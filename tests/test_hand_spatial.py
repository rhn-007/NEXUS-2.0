import math
import unittest

from hand_control.filters import OneEuroFilter, RotationTracker
from hand_control.spatial import SpatialPanel
from tests.hand_fakes import Rig


def two_panels():
    return [SpatialPanel("p1", 0.30, 0.40), SpatialPanel("p2", 0.70, 0.40)]


class PanelTests(unittest.TestCase):
    def rig(self, panels=None, **settings):
        return Rig(panels or two_panels(), windows=False, **settings)

    def test_grab_keeps_offset_and_follows_hand_in_the_same_direction(self):
        rig = self.rig()
        rig.feed(("Right", "pinch", 0.34, 0.43))
        self.assertAlmostEqual(rig.panel().x, 0.30, places=3)  # no snap
        rig.feed(("Right", "pinch", 0.44, 0.53))
        self.assertAlmostEqual(rig.panel().x, 0.40, places=3)
        self.assertAlmostEqual(rig.panel().y, 0.50, places=3)

    def test_release_leaves_panel_in_place(self):
        rig = self.rig()
        rig.feed(("Right", "pinch", 0.3, 0.4))
        state = rig.feed(("Right", "open_palm", 0.3, 0.4))
        self.assertEqual(state["held_by"], {})
        self.assertEqual(state["last_event"], ("released", "Right", "p1"))

    def test_brief_pinch_dropout_keeps_hold(self):
        rig = self.rig(release_confirm_frames=2)
        rig.feed(("Right", "pinch", 0.3, 0.4))
        self.assertTrue(rig.feed(("Right", "unknown", 0.3, 0.4))["held_by"])
        self.assertTrue(rig.feed(("Right", "pinch", 0.3, 0.4))["held_by"])

    def test_fist_never_grabs(self):
        rig = self.rig()
        self.assertEqual(rig.feed(("Right", "fist", 0.3, 0.4), times=5)["held_by"], {})

    def test_tracking_dropout_pauses_then_resumes_without_a_jump(self):
        rig = self.rig(tracking_grace_frames=3)
        rig.feed(("Right", "pinch", 0.3, 0.4))
        self.assertTrue(rig.feed(times=2)["held_by"])
        rig.feed(("Right", "pinch", 0.36, 0.4))
        self.assertAlmostEqual(rig.panel().x, 0.30, places=3)
        rig.feed(("Right", "pinch", 0.40, 0.4))
        self.assertAlmostEqual(rig.panel().x, 0.34, places=3)

    def test_long_dropout_or_teleport_cancels(self):
        rig = self.rig(tracking_grace_frames=2)
        rig.feed(("Right", "pinch", 0.3, 0.4))
        self.assertEqual(rig.feed(times=3)["held_by"], {})
        rig.feed(("Right", "open_palm", 0.3, 0.4))
        rig.feed(("Right", "pinch", 0.3, 0.4))
        # One wild frame is ignored; a second one confirms the jump.
        self.assertEqual(rig.feed(("Right", "pinch", 0.9, 0.9))["held_by"], {"Right": "p1"})
        self.assertEqual(rig.feed(("Right", "pinch", 0.9, 0.9))["held_by"], {})
        self.assertAlmostEqual(rig.panel().x, 0.30, places=3)

    def test_topmost_overlapping_panel_wins_and_ownership_is_stable(self):
        rig = self.rig([SpatialPanel("p1", 0.40, 0.40), SpatialPanel("p2", 0.45, 0.40)])
        self.assertEqual(rig.feed(("Right", "pinch", 0.42, 0.40))["held_by"], {"Right": "p2"})
        for x in (0.40, 0.35, 0.30, 0.35, 0.45):
            self.assertEqual(rig.feed(("Right", "pinch", x, 0.40))["held_by"], {"Right": "p2"})
        self.assertEqual(rig.panel("p1").x, 0.40)

    def test_second_hand_cannot_take_or_reach_beneath_an_owned_panel(self):
        rig = self.rig([SpatialPanel("p1", 0.40, 0.40), SpatialPanel("p2", 0.45, 0.40)])
        state = rig.feed(("Right", "pinch", 0.45, 0.40), ("Left", "pinch", 0.45, 0.40))
        self.assertEqual(state["held_by"], {"Right": "p2"})

    def test_two_hands_move_two_panels_independently(self):
        rig = self.rig()
        rig.feed(("Right", "pinch", 0.3, 0.4), ("Left", "pinch", 0.7, 0.4))
        rig.feed(("Right", "pinch", 0.2, 0.4), ("Left", "pinch", 0.8, 0.5))
        self.assertAlmostEqual(rig.panel("p1").x, 0.2, places=3)
        self.assertAlmostEqual(rig.panel("p2").x, 0.8, places=3)

    def test_resize_from_corner_and_limits(self):
        rig = self.rig([SpatialPanel("p1", 0.40, 0.40, 0.24, 0.18)])
        state = rig.feed(("Right", "pinch", 0.52, 0.49))
        self.assertEqual(state["held_modes"], {"Right": "resize"})
        rig.feed(("Right", "pinch", 0.62, 0.59))
        self.assertAlmostEqual(rig.panel().width, 0.34, places=2)
        self.assertAlmostEqual(rig.panel().height, 0.28, places=2)
        rig.feed(("Right", "pinch", 0.45, 0.42))
        self.assertGreaterEqual(rig.panel().width, 0.17 - 1e-9)

    def test_wrist_twist_rotates_across_the_angle_wrap(self):
        rig = self.rig(tracking_grace_frames=2)
        hand = ("Right", "pinch", 0.3, 0.4)
        rig.feed(hand, angles={"Right": math.radians(170)})
        for degrees in (180, -170, -160):
            rig.feed(hand, times=20, angles={"Right": math.radians(degrees)})
        self.assertAlmostEqual(math.degrees(rig.panel().rotation), 30, delta=1)

    def test_hidden_panel_cancels(self):
        rig = self.rig()
        rig.feed(("Right", "pinch", 0.3, 0.4))
        rig.panel().visible = False
        self.assertEqual(rig.feed(("Right", "pinch", 0.4, 0.4))["held_by"], {})

    def test_deactivation_releases(self):
        rig = self.rig()
        rig.feed(("Right", "pinch", 0.3, 0.4))
        self.assertEqual(rig.feed(("Right", "pinch", 0.3, 0.4), active=False)["held_by"], {})


class FilterTests(unittest.TestCase):
    def test_rotation_ignores_jitter_and_spikes(self):
        tracker = RotationTracker(smoothing=0.6, deadzone=math.radians(8))
        tracker.update(0.0, 1 / 30)
        for index in range(60):
            out = tracker.update(math.radians(3 if index % 2 else -3), 1 / 30)
        self.assertEqual(out, 0.0)
        self.assertEqual(tracker.update(2.5, 1 / 30), 0.0)

    def test_one_euro_reduces_noise_but_follows_motion(self):
        smooth = OneEuroFilter(3.0, 8.0)
        values = [smooth(0.5 + (0.004 if i % 2 else -0.004), 1 / 30) for i in range(60)]
        self.assertLess(max(values[30:]) - min(values[30:]), 0.005)
        for _ in range(10):
            value = smooth(0.8, 1 / 30)
        self.assertAlmostEqual(value, 0.8, delta=0.01)


if __name__ == "__main__":
    unittest.main()
