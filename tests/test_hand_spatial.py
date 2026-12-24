import unittest
from types import SimpleNamespace

from hand_control.activation import ActivationStatus
from hand_control.gesture_recognizer import Gesture, GestureDetection
from hand_control.protocol import HandWorkerSnapshot
from hand_control.spatial import SpatialInteractionEngine, SpatialPanel


def frame(gesture="pinch", positions=(("Right", 0.32, 0.46, 0.0),), active=True, angles=(("Right", 0.0),)):
    detections = tuple(
        GestureDetection(Gesture(gesture), side, 0.9, {})
        for side, *_ in positions
    )
    return HandWorkerSnapshot(
        detections=detections,
        activation=ActivationStatus(active, "active" if active else "disabled", 0.0),
        fps=30.0, hands_detected=len(positions), running=True,
        hand_positions=positions, hand_angles=angles,
    )


class SpatialInteractionTests(unittest.TestCase):
    def setUp(self):
        self.engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.30, 0.40), SpatialPanel("p2", 0.70, 0.40)],
            smoothing=1.0,
            mirror_x=False,
            grab_confirm_frames=1,
            release_confirm_frames=1,
        )

    def test_default_workspace_mirrors_horizontal_hand_coordinates(self):
        engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.30, 0.40)],
            smoothing=1.0,
            grab_confirm_frames=1,
        )
        state = engine.update(frame(positions=(("Right", 0.70, 0.40, 0.0),)))
        self.assertEqual(state["held_by"], {"Right": "p1"})
        self.assertAlmostEqual(state["hands"]["Right"][0], 0.30)

        state = engine.update(frame(positions=(("Right", 0.48, 0.40, 0.0),)))
        self.assertAlmostEqual(engine.panels["p1"].x, 0.52)
        self.assertAlmostEqual(state["hands"]["Right"][0], 0.52)

    def test_default_smoothing_and_grab_radius_are_responsive(self):
        engine = SpatialInteractionEngine()
        self.assertAlmostEqual(engine.smoothing, 0.85)
        self.assertAlmostEqual(engine.grab_radius, 0.28)
        self.assertEqual(engine.grab_confirm_frames, 2)
        self.assertEqual(engine.release_confirm_frames, 2)
        self.assertEqual(engine.tracking_loss_frames, 3)

    def test_pinching_hand_grabs_nearest_panel_and_moves_it(self):
        state = self.engine.update(frame(positions=(("Right", 0.30, 0.40, 0.0),)))
        self.assertEqual(state["held_by"], {"Right": "p1"})
        self.engine.update(frame(positions=(("Right", 0.52, 0.62, -0.1),)))
        panel = self.engine.panels["p1"]
        self.assertAlmostEqual(panel.x, 0.52)
        self.assertAlmostEqual(panel.y, 0.62)

    def test_opening_hand_releases_panel_and_panel_stays_put(self):
        self.engine.update(frame(positions=(("Right", 0.30, 0.40, 0.0),)))
        released = frame("open_palm", (("Right", 0.30, 0.40, 0.0),))
        state = self.engine.update(released)
        self.assertEqual(state["held_by"], {})
        self.assertEqual(state["last_event"], ("released", "Right", "p1"))
        self.assertAlmostEqual(self.engine.panels["p1"].x, 0.30)

    def test_grab_requires_consecutive_pinch_frames(self):
        engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.30, 0.40)], mirror_x=False,
            grab_confirm_frames=2,
        )
        self.assertEqual(engine.update(frame())["held_by"], {})
        self.assertEqual(engine.update(frame())["held_by"], {"Right": "p1"})

    def test_brief_pinch_dropout_does_not_release_panel(self):
        engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.30, 0.40)], mirror_x=False,
            grab_confirm_frames=1, release_confirm_frames=2,
        )
        engine.update(frame())
        self.assertEqual(engine.update(frame("open_palm"))["held_by"], {"Right": "p1"})
        self.assertEqual(engine.update(frame())["held_by"], {"Right": "p1"})
        self.assertEqual(engine.update(frame("open_palm"))["held_by"], {"Right": "p1"})
        self.assertEqual(engine.update(frame("open_palm"))["held_by"], {})

    def test_brief_tracking_dropout_keeps_grab_and_panel_position(self):
        engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.30, 0.40)], mirror_x=False,
            grab_confirm_frames=1, tracking_loss_frames=2,
        )
        engine.update(frame())
        before = (engine.panels["p1"].x, engine.panels["p1"].y)
        missing = frame(positions=())
        self.assertEqual(engine.update(missing)["held_by"], {"Right": "p1"})
        self.assertEqual(engine.update(missing)["held_by"], {"Right": "p1"})
        self.assertEqual((engine.panels["p1"].x, engine.panels["p1"].y), before)
        self.assertEqual(engine.update(missing)["held_by"], {})

    def test_both_hands_can_hold_different_panels(self):
        state = self.engine.update(frame(positions=(
            ("Left", 0.70, 0.40, 0.0), ("Right", 0.30, 0.40, 0.0)
        )))
        self.assertEqual(state["held_by"], {"Left": "p2", "Right": "p1"})

    def test_same_panel_cannot_be_grabbed_by_two_hands(self):
        state = self.engine.update(frame(positions=(
            ("Left", 0.30, 0.40, 0.0), ("Right", 0.30, 0.40, 0.0)
        )))
        self.assertEqual(len(state["held_by"]), 1)

    def test_tracking_loss_or_deactivation_releases_everything(self):
        self.engine.update(frame())
        inactive = frame(active=False)
        self.assertEqual(self.engine.update(inactive)["held_by"], {})

    def test_inactive_tracking_shows_hands_but_does_not_grab(self):
        state = self.engine.update(frame(active=False))
        self.assertEqual(state["held_by"], {})
        self.assertIn("Right", state["hands"])
        self.assertFalse(state["active"])

    def test_far_hand_does_not_grab_panel(self):
        state = self.engine.update(frame(positions=(("Right", 0.95, 0.95, 0.0),)))
        self.assertEqual(state["held_by"], {})

    def test_non_finite_hand_coordinates_are_ignored(self):
        state = self.engine.update(frame(positions=(("Right", float("nan"), 0.4, 0.0),)))
        self.assertEqual(state["held_by"], {})

    def test_pinch_on_bottom_right_handle_resizes_panel(self):
        engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.40, 0.40, 0.24, 0.18)],
            mirror_x=False, grab_confirm_frames=1, release_confirm_frames=1,
        )
        # The lower-right handle is at (0.52, 0.49).
        state = engine.update(frame(positions=(("Right", 0.52, 0.49, 0.0),)))
        self.assertEqual(state["held_by"], {"Right": "p1"})
        self.assertEqual(state["held_modes"], {"Right": "resize"})

        state = engine.update(frame(positions=(("Right", 0.66, 0.62, 0.0),)))
        panel = state["panels"][0]
        self.assertAlmostEqual(panel["width"], 0.38)
        self.assertAlmostEqual(panel["height"], 0.31)
        self.assertAlmostEqual(panel["x"], 0.47)
        self.assertAlmostEqual(panel["y"], 0.465)

    def test_resize_handle_follows_rotated_panel(self):
        engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.50, 0.50, 0.24, 0.18, 1.57079632679)],
            mirror_x=False, grab_confirm_frames=1, release_confirm_frames=1,
        )
        state = engine.update(frame(positions=(("Right", 0.41, 0.62, 0.0),)))
        self.assertEqual(state["held_modes"], {"Right": "resize"})

        state = engine.update(frame(positions=(("Right", 0.35, 0.70, 0.0),)))
        panel = state["panels"][0]
        self.assertAlmostEqual(panel["width"], 0.32)
        self.assertAlmostEqual(panel["height"], 0.24)
        self.assertAlmostEqual(panel["x"], 0.47)
        self.assertAlmostEqual(panel["y"], 0.54)

    def test_pinching_hand_rotates_panel_with_wrist(self):
        engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.30, 0.40)],
            mirror_x=False, grab_confirm_frames=1, release_confirm_frames=1,
        )
        state = engine.update(frame(
            "pinch", (("Right", 0.30, 0.40, 0.0),),
            angles=(("Right", 0.0),),
        ))
        self.assertEqual(state["held_by"], {"Right": "p1"})
        self.assertEqual(state["held_modes"], {"Right": "move"})

        state = engine.update(frame(
            "pinch", (("Right", 0.30, 0.40, 0.0),),
            angles=(("Right", 0.65),),
        ))
        self.assertAlmostEqual(state["panels"][0]["rotation"], 0.47, places=6)

    def test_small_wrist_angle_noise_does_not_rotate_panel(self):
        engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.30, 0.40)],
            mirror_x=False, grab_confirm_frames=1, release_confirm_frames=1,
        )
        engine.update(frame("pinch", angles=(("Right", 0.0),)))
        state = engine.update(frame("pinch", angles=(("Right", 0.10),)))
        self.assertAlmostEqual(state["panels"][0]["rotation"], 0.0)

    def test_closed_fist_does_not_grab_or_rotate_panel(self):
        state = self.engine.update(frame(
            "fist", (("Right", 0.30, 0.40, 0.0),),
            angles=(("Right", 0.8),),
        ))
        self.assertEqual(state["held_by"], {})
        self.assertAlmostEqual(state["panels"][0]["rotation"], 0.0)

    def test_rotation_uses_shortest_angle_across_pi_boundary(self):
        engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.30, 0.40, rotation=3.10)],
            mirror_x=False, grab_confirm_frames=1, release_confirm_frames=1,
        )
        engine.update(frame(
            "pinch", (("Right", 0.30, 0.40, 0.0),),
            angles=(("Right", 3.10),),
        ))
        state = engine.update(frame(
            "two_finger_cursor", (("Right", 0.30, 0.40, 0.0),),
            angles=(("Right", -2.70),),
        ))
        self.assertAlmostEqual(state["panels"][0]["rotation"], -2.88, places=6)

    def test_open_hand_releases_rotating_panel(self):
        engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.30, 0.40)],
            mirror_x=False, grab_confirm_frames=1, release_confirm_frames=1,
        )
        engine.update(frame(
            "two_finger_cursor", (("Right", 0.30, 0.40, 0.0),),
            angles=(("Right", 0.0),),
        ))
        state = engine.update(frame(
            "open_palm", (("Right", 0.30, 0.40, 0.0),),
            angles=(("Right", 0.0),),
        ))
        self.assertEqual(state["held_by"], {})
        self.assertEqual(state["last_event"], ("released", "Right", "p1"))

    def test_panel_move_keeps_entire_panel_inside_workspace(self):
        engine = SpatialInteractionEngine(
            panels=[SpatialPanel("p1", 0.30, 0.40)],
            mirror_x=False, grab_confirm_frames=1, release_confirm_frames=1,
            smoothing=1.0,
        )
        engine.update(frame())
        state = engine.update(frame(positions=(("Right", 1.0, 1.0, 0.0),)))
        panel = state["panels"][0]
        self.assertLessEqual(panel["x"] + panel["width"] / 2, 1.0)
        self.assertLessEqual(panel["y"] + panel["height"] / 2, 1.0)


if __name__ == "__main__":
    unittest.main()
