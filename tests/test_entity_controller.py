"""Pure-Python tests for the shared entity controller (no OpenGL needed)."""

import unittest

from desktop.entity.controller import VALID_STATES, EntityController


def run(ctrl, seconds, fps=60):
    t = 0.0
    for _ in range(int(seconds * fps)):
        t += 1.0 / fps
        ctrl.advance(t) if _accepts_time(ctrl) else ctrl.advance()
    return ctrl.snapshot()


def _accepts_time(ctrl):
    import inspect
    return len(inspect.signature(ctrl.advance).parameters) > 0


class EntityControllerTests(unittest.TestCase):
    def test_all_states_accepted(self):
        ctrl = EntityController()
        for state in VALID_STATES:
            ctrl.set_state(state)
            self.assertEqual(ctrl.state, state)

    def test_snapshot_has_core_keys(self):
        snap = run(EntityController(), 0.2)
        for key in ("energy", "core", "gates", "power", "boot"):
            self.assertIn(key, snap)

    def test_clock_is_continuous_across_state_change(self):
        ctrl = EntityController()
        before = run(ctrl, 1.0)["clk"]
        ctrl.set_state("thinking")
        after = run(ctrl, 1 / 60)["clk"]
        for a, b in zip(before, after):
            self.assertLess(abs(b - a), 5.0)


if __name__ == "__main__":
    unittest.main()
