"""Tests for the orb's measurement and resolution logic (no Qt, no display).

They prove the statistics are computed from the frames given to them and that
the engine renders at exactly the size it is asked for. They do not measure
real frame rates on Windows; run with NEXUS_ORB_LOG=1 for that.
"""

import unittest

from desktop import perf_log
from desktop.orb_engine import MAX_RES, MIN_RES, OrbEngine


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FrameStatsTests(unittest.TestCase):

    def run_frames(self, stats, clock, count, interval, engine_ms=10.0):
        for _ in range(count):
            clock.now += interval
            stats.frame(interval, engine_ms, 2.0)

    def test_fps_comes_from_the_intervals_given(self):
        clock = FakeClock()
        stats = perf_log.FrameStats("t", clock)
        self.run_frames(stats, clock, 60, 1 / 30.0)
        self.assertAlmostEqual(stats.current_fps(), 30.0, places=1)
        self.assertAlmostEqual(stats.average_fps(), 30.0, places=1)

    def test_phases_are_kept_separately_for_before_and_during(self):
        clock = FakeClock()
        stats = perf_log.FrameStats("t", clock)
        self.run_frames(stats, clock, 90, 1 / 30.0)
        finished = stats.set_phase("thinking")
        self.assertIn("phase=idle", finished)
        self.run_frames(stats, clock, 95, 1 / 19.0)
        self.assertAlmostEqual(stats.average_fps("idle"), 30.0, places=1)
        self.assertAlmostEqual(stats.average_fps("thinking"), 19.0, places=1)

    def test_same_phase_is_not_a_change(self):
        stats = perf_log.FrameStats("t", FakeClock())
        self.assertIsNone(stats.set_phase("idle"))

    def test_slowest_second_and_worst_frame(self):
        clock = FakeClock()
        stats = perf_log.FrameStats("t", clock)
        self.run_frames(stats, clock, 40, 1 / 30.0)
        self.run_frames(stats, clock, 12, 1 / 10.0)      # a stall
        totals = stats.phases["idle"]
        self.assertAlmostEqual(totals.worst_interval_ms, 100.0, places=3)
        self.assertGreater(totals.slowest_fps, 0.0)
        self.assertLess(totals.slowest_fps, 30.0)

    def test_summary_without_frames_does_not_invent_numbers(self):
        self.assertIn("no frames", perf_log.FrameStats("t").summary("thinking"))

    def test_logging_is_off_unless_asked_for(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NEXUS_ORB_LOG", None)
            self.assertFalse(perf_log.logging_enabled())
        with mock.patch.dict(os.environ, {"NEXUS_ORB_LOG": "1"}):
            self.assertTrue(perf_log.logging_enabled())


class EngineResolutionTests(unittest.TestCase):

    def test_renders_at_the_requested_size(self):
        engine = OrbEngine("companion", transparent=True, res=264)
        engine.step(0.033)
        frame = engine.render()
        self.assertEqual(frame.shape, (264, 264, 4))

    def test_size_is_clamped_and_multiple_of_four(self):
        self.assertEqual(OrbEngine("companion", res=10).res, MIN_RES)
        self.assertEqual(OrbEngine("companion", res=99999).res, MAX_RES)
        self.assertEqual(OrbEngine("companion", res=263).res % 4, 0)

    def test_detail_follows_the_area(self):
        small = OrbEngine("companion", res=200).cfg["dust"]
        large = OrbEngine("companion", res=400).cfg["dust"]
        self.assertGreater(large, small)

    def test_presets_unchanged_without_a_size(self):
        self.assertEqual(OrbEngine("balanced").res, 512)
        self.assertEqual(OrbEngine("companion").res, 256)
        self.assertEqual(OrbEngine("companion").fps, 30)


if __name__ == "__main__":
    unittest.main()
