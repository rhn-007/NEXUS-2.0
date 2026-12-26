"""Unified Windows + NEXUS behaviour, with a fake desktop."""
import unittest

from hand_control.settings import HandSettings, load_settings, save_settings
from hand_control.spatial import SpatialPanel
from tests.hand_fakes import Rig, snap

# Screen fractions: window 1 is x<0.25, window 2 is x>=0.75, p1 is centred (0.5, 0.3).
W1, W2, P1, DESK = (0.1, 0.6), (0.85, 0.6), (0.5, 0.3), (0.5, 0.9)


def hand(side, gesture, where):
    return (side, gesture, *where)


class WindowsTests(unittest.TestCase):
    def test_two_finger_cursor_moves_cursor_without_mirroring(self):
        rig = Rig()
        rig.feed(("Right", "two_finger_cursor", 0.75, 0.5))
        x, y = rig.desktop.calls("move_cursor")[-1][1:]
        self.assertAlmostEqual(x, 0.75 * 1599, delta=1)
        self.assertAlmostEqual(y, 0.5 * 999, delta=1)

    def test_short_pinch_is_one_click_and_held_pinch_does_not_repeat(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", W1))
        rig.feed(hand("Right", "open_palm", W1), times=5)
        self.assertEqual(rig.desktop.calls("button"), [("button", True), ("button", False)])

    def test_two_quick_pinches_land_on_the_same_pixel(self):
        rig = Rig()
        for x in (0.100, 0.108):
            rig.feed(("Right", "pinch", x, 0.6))
            rig.feed(("Right", "open_palm", x, 0.6))
        self.assertEqual(len(rig.desktop.calls("button")), 4)
        self.assertEqual(rig.desktop.calls("move_cursor")[-1],
                         rig.desktop.calls("move_cursor")[0])

    def test_drag_presses_at_start_and_releases_at_end(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", W1))
        rig.feed(("Right", "pinch", 0.2, 0.7), times=3)
        rig.feed(("Right", "open_palm", 0.2, 0.7))
        self.assertEqual(rig.desktop.calls("button"), [("button", True), ("button", False)])

    def test_holding_still_presses_and_holds(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", W1), times=30)
        self.assertEqual(rig.desktop.calls("button"), [("button", True)])

    def test_cancelled_drag_sends_escape_before_releasing(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", W1))
        rig.feed(("Right", "pinch", 0.2, 0.7))
        rig.feed(active=False)
        names = [item[0] for item in rig.desktop.log if item[0] in ("keys", "button")]
        self.assertEqual(names, ["button", "keys", "button"])

    def test_hand_returning_elsewhere_cancels_a_drag(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", W1), times=30)
        rig.feed(times=2)
        rig.feed(("Right", "pinch", 0.22, 0.75))
        self.assertEqual(rig.d.interactions, {})
        self.assertEqual(rig.desktop.calls("button")[-1], ("button", False))

    def test_holding_a_sensitive_control_does_not_press_it(self):
        rig = Rig()
        rig.desktop.sensitive = "delete"
        rig.feed(hand("Right", "pinch", W1), times=40)
        self.assertEqual(rig.desktop.calls("button"), [])

    def test_cancelled_hold_releases_away_from_the_control(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", W1), times=30)
        rig.feed(active=False)
        order = [item for item in rig.desktop.log if item[0] in ("move_cursor", "button")]
        self.assertNotEqual(order[-2], order[0])
        self.assertEqual(order[-1], ("button", False))

    def test_rejected_button_up_is_retried(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", W1), times=30)
        real = rig.desktop.button

        def refuse(down):
            raise OSError("locked")

        rig.desktop.button = refuse
        rig.feed(active=False)
        rig.desktop.button = real
        rig.d.watchdog(rig.now)
        self.assertEqual(rig.desktop.calls("button")[-1], ("button", False))

    def test_hand_that_returns_still_pinched_does_not_click(self):
        rig = Rig(tracking_grace_frames=1)
        rig.feed(hand("Right", "pinch", W1))
        rig.feed(times=3)
        rig.feed(hand("Right", "pinch", W1), times=3)
        self.assertEqual(rig.d.interactions, {})
        rig.feed(hand("Left", "two_finger_cursor", W2))
        self.assertEqual(rig.d._pointer_owner, "Left")

    def test_stalled_camera_releases_the_button(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", W1), times=30)
        rig.d.watchdog(rig.now + 1.0)
        self.assertEqual(rig.desktop.calls("button")[-1], ("button", False))

    def test_stopped_worker_releases_the_button(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", W1), times=30)
        rig.d.update(snap(running=False), now=rig.now + 0.1)
        self.assertEqual(rig.desktop.calls("button")[-1], ("button", False))

    def test_title_bar_drag_moves_window_and_resize_zone_resizes(self):
        rig = Rig()
        rig.desktop.zones[1] = "caption"
        rig.feed(hand("Right", "pinch", W1))
        rig.feed(("Right", "pinch", 0.2, 0.6))
        self.assertEqual(rig.desktop.windows[1][:2], (160, 0))
        rig.feed(("Right", "open_palm", 0.2, 0.6))
        rig.desktop.zones[2] = "resize"
        rig.feed(hand("Right", "pinch", W2), times=1)
        self.assertEqual(rig.desktop.windows[2], (1200, 0, 400, 1000))

    def test_window_resize(self):
        rig = Rig()
        rig.desktop.zones[1] = "resize"
        rig.feed(("Right", "pinch", 0.1, 0.6))
        rig.feed(("Right", "pinch", 0.2, 0.6))
        self.assertEqual(rig.desktop.windows[1], (0, 0, 560, 1000))

    def test_refused_window_move_cancels_cleanly(self):
        rig = Rig()
        rig.desktop.zones[1] = "caption"
        rig.desktop.fail = True
        rig.feed(hand("Right", "pinch", W1))
        state = rig.feed(("Right", "pinch", 0.2, 0.6))
        self.assertIn("refused", state["message"])
        self.assertEqual(rig.d.interactions, {})

    def test_right_click_once_per_pose(self):
        rig = Rig()
        rig.feed(hand("Right", "three_fingers", W1), times=60)
        self.assertEqual(len(rig.desktop.calls("right_click")), 1)

    def test_scroll_both_axes_and_stops_with_the_pose(self):
        for moved, horizontal in (((0.1, 0.4), False), ((0.2, 0.6), True)):
            rig = Rig()
            rig.feed(hand("Right", "point", W1), times=7)
            rig.feed(("Right", "point", *moved))
            self.assertTrue(rig.desktop.calls("wheel"), horizontal)
            rig.feed(("Right", "open_palm", *moved))
            count = len(rig.desktop.calls("wheel"))
            rig.feed(("Right", "open_palm", 0.1, 0.9))
            self.assertEqual(len(rig.desktop.calls("wheel")), count)
            self.assertEqual(rig.desktop.calls("button"), [])

    def test_sensitive_control_needs_a_second_pinch(self):
        rig = Rig()
        rig.desktop.sensitive = "delete"
        for expected in (0, 2):
            rig.feed(hand("Right", "pinch", W1))
            rig.feed(hand("Right", "open_palm", W1))
            self.assertEqual(len(rig.desktop.calls("button")), expected)

    def test_activation_pose_must_be_dropped_first(self):
        rig = Rig()
        rig.feed(hand("Right", "peace", W1), active=False, times=3)
        rig.feed(hand("Right", "peace", W1), times=3)
        self.assertEqual(rig.d.interactions, {})

    def test_fist_minimizes_foreground_window_after_a_short_hold(self):
        rig = Rig()
        rig.feed(hand("Right", "fist", W1), dt=0.1, times=3)
        self.assertEqual(rig.desktop.calls("minimize"), [])
        rig.feed(hand("Right", "fist", W1), dt=0.1)
        self.assertEqual(rig.desktop.calls("minimize"), [("minimize", 1)])

    def test_held_fist_minimizes_only_once_until_released(self):
        rig = Rig()
        rig.feed(hand("Right", "fist", W1), dt=0.1, times=15)
        self.assertEqual(rig.desktop.calls("minimize"), [("minimize", 1)])
        rig.feed(hand("Right", "open_palm", W1), dt=0.1, times=2)
        rig.feed(hand("Right", "fist", W1), dt=0.1, times=5)
        self.assertEqual(rig.desktop.calls("minimize"), [("minimize", 1), ("minimize", 1)])

    def test_swipes_switch_and_minimise(self):
        rig = Rig()
        rig.feed(hand("Right", "open_palm", W1), events=("swipe_right",))
        rig.feed(hand("Right", "open_palm", W1), events=("swipe_down",))
        self.assertEqual(rig.desktop.calls("keys"), [("keys", "alt", "tab")])
        self.assertEqual(rig.desktop.calls("minimize"), [("minimize", 1)])

    def test_swipe_is_blocked_when_another_hand_is_present(self):
        rig = Rig()
        rig.feed(hand("Right", "open_palm", W1),
                 hand("Left", "fist", W2), events=("swipe_right",))
        self.assertEqual(rig.desktop.calls("keys"), [])
        self.assertEqual(rig.desktop.calls("maximize"), [])
        self.assertEqual(rig.desktop.calls("minimize"), [])

    def test_windows_disabled_sends_nothing(self):
        rig = Rig(windows_enabled=False)
        rig.feed(hand("Right", "point", W1))
        rig.feed(hand("Right", "pinch", W1))
        self.assertEqual(rig.desktop.log, [])


class UnifiedTests(unittest.TestCase):
    def test_panel_and_window_simultaneously_in_either_hand(self):
        for panel_hand, other in (("Right", "Left"), ("Left", "Right")):
            rig = Rig()
            rig.desktop.zones[1] = "caption"
            rig.feed(hand(panel_hand, "pinch", P1), hand(other, "pinch", W1))
            rig.feed((panel_hand, "pinch", 0.6, 0.3), (other, "pinch", 0.2, 0.6))
            self.assertAlmostEqual(rig.panel().x, 0.6, places=2)
            self.assertEqual(rig.desktop.windows[1][:2], (160, 0))

    def test_panel_grab_with_one_hand_and_cursor_with_the_other(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", P1), hand("Left", "two_finger_cursor", W1))
        rig.feed(("Right", "pinch", 0.6, 0.3), ("Left", "two_finger_cursor", 0.2, 0.6))
        self.assertAlmostEqual(rig.panel().x, 0.6, places=2)
        self.assertEqual(len(rig.desktop.calls("move_cursor")), 2)
        self.assertEqual(rig.desktop.calls("button"), [])

    def test_two_windows_move_at_once(self):
        rig = Rig()
        rig.desktop.zones.update({1: "caption", 2: "caption"})
        rig.feed(hand("Right", "pinch", W2), hand("Left", "pinch", W1))
        rig.feed(("Right", "pinch", 0.75, 0.6), ("Left", "pinch", 0.2, 0.6))
        self.assertEqual(rig.desktop.windows[1][0], 160)
        self.assertEqual(rig.desktop.windows[2][0], 1040)

    def test_one_mouse_drag_at_a_time(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", W1), times=30)
        rig.feed(hand("Right", "pinch", W1), hand("Left", "pinch", W2))
        state = rig.feed(hand("Right", "pinch", W1), hand("Left", "open_palm", W2))
        self.assertEqual(rig.desktop.calls("button"), [("button", True)])
        self.assertEqual(list(rig.d.interactions), ["Right"])
        self.assertIn("in use", state["message"])

    def test_second_hand_scrolls_without_stealing_the_busy_pointer(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", W1), times=30)
        moves = len(rig.desktop.calls("move_cursor"))
        rig.feed(hand("Right", "pinch", W1), hand("Left", "point", W2), times=7)
        rig.feed(hand("Right", "pinch", W1), ("Left", "point", 0.85, 0.4))
        self.assertTrue(rig.desktop.calls("wheel"))
        self.assertEqual(len(rig.desktop.calls("move_cursor")), moves)

    def test_second_hand_cannot_take_an_owned_window(self):
        rig = Rig()
        rig.desktop.zones[1] = "caption"
        rig.feed(hand("Right", "pinch", W1))
        rig.feed(hand("Right", "pinch", W1), hand("Left", "pinch", W1))
        self.assertEqual(list(rig.d.interactions), ["Right"])

    def test_panel_over_window_wins_without_touching_windows(self):
        rig = Rig([SpatialPanel("p1", 0.1, 0.6)])
        rig.feed(hand("Right", "pinch", W1))
        rig.feed(("Right", "pinch", 0.4, 0.6))
        rig.feed(("Right", "open_palm", 0.4, 0.6))
        self.assertEqual(rig.desktop.log, [])

    def test_window_drag_does_not_switch_to_a_panel_it_crosses(self):
        rig = Rig()
        rig.desktop.zones[1] = "caption"
        rig.feed(hand("Right", "pinch", W1))
        for step in range(1, 9):  # a real hand crosses over several frames
            x = W1[0] + (P1[0] - W1[0]) * step / 8
            y = W1[1] + (P1[1] - W1[1]) * step / 8
            rig.feed(("Right", "pinch", x, y))
        self.assertEqual(rig.d.interactions["Right"].target_id, 1)
        self.assertEqual(rig.panel().x, 0.5)

    def test_closed_window_cancels_and_hand_can_take_another_target(self):
        rig = Rig()
        rig.desktop.zones[1] = "caption"
        rig.feed(hand("Right", "pinch", W1))
        del rig.desktop.windows[1]
        rig.feed(("Right", "pinch", 0.12, 0.6))
        self.assertEqual(rig.d.interactions, {})
        rig.feed(("Right", "open_palm", 0.3, 0.45))
        rig.feed(("Right", "open_palm", *P1), times=2)
        rig.feed(hand("Right", "pinch", P1))
        self.assertEqual(rig.d.interactions["Right"].target_id, "p1")

    def test_lost_hand_is_not_replaced_by_the_other(self):
        rig = Rig()
        rig.feed(hand("Right", "pinch", P1))
        state = rig.feed(hand("Left", "pinch", P1))
        self.assertEqual(state["held_by"], {"Right": "p1"})


class SettingsTests(unittest.TestCase):
    def test_round_trip_and_bad_values(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.json"
            save_settings(HandSettings(cursor_sensitivity=2.0), path)
            self.assertEqual(load_settings(path).cursor_sensitivity, 2.0)
            path.write_text("not json")
            self.assertEqual(load_settings(path), HandSettings())
        bad = HandSettings(left=0.9, right=0.1, scroll_sensitivity=99).validated()
        self.assertEqual((bad.left, bad.scroll_sensitivity), (0.15, 4.0))


class HostAndCommandTests(unittest.TestCase):
    def test_start_stop_restart_releases_holds(self):
        from hand_control.host import HandIntelligence

        class Service:
            def __init__(self, **kwargs):
                self.controller, self.is_running = kwargs["controller"], False

            def start(self):
                self.controller.start()
                self.is_running = True

            def stop(self, timeout=None):
                self.is_running = False
                return True

        host = HandIntelligence(settings=HandSettings(), windows=False, service_factory=Service)
        for _ in range(2):
            host.start()
            self.assertTrue(host.running)
            self.assertTrue(host.stop())
            self.assertFalse(host.running)

    def test_command_only_matches_hand_control(self):
        from core.hand_control_command import HandControlCommand
        command = HandControlCommand()
        self.assertIsNone(command.handle("open notepad"))
        self.assertIsNone(command.handle("how does hand control work"))
        self.assertEqual(command.handle("Hand control status."), "Hand control is off.")
        self.assertEqual(command.handle("stop hand control"), "Hand control is already off.")


if __name__ == "__main__":
    unittest.main()
