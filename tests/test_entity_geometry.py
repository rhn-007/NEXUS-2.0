"""Regression tests for the dense, particulate NEXUS entity core."""

import unittest

import numpy as np

from desktop.entity.geometry import COUNTS, Geometry


class EntityCoreGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.geometry = Geometry()

    def test_core_is_a_dense_particle_volume_not_a_hollow_ring(self):
        cloud = self.geometry.points["cloud"]
        self.assertEqual(len(cloud), COUNTS["cloud"])
        positions = cloud[:, :3]
        radii = np.linalg.norm(positions, axis=1)
        # Most of the core mass must remain close to the centre.
        self.assertGreater(float(np.mean(radii < 0.20)), 0.65)
        self.assertTrue(np.isfinite(cloud).all())

    def test_white_hot_heart_is_particle_based(self):
        hot = self.geometry.points["hot"]
        self.assertGreaterEqual(len(hot), 24)
        self.assertLess(float(np.max(np.linalg.norm(hot[:, :3], axis=1))), 0.10)
        self.assertTrue(np.isfinite(hot).all())


if __name__ == "__main__":
    unittest.main()
