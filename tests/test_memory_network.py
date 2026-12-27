"""Regression tests for evidence-based neural memory graph construction."""
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

from desktop.memory_network import MemoryPage, build_memory_graph


class MemoryGraphTests(unittest.TestCase):
    def test_nodes_come_only_from_supplied_records(self):
        nodes, edges = build_memory_graph({
            "facts": [{"id": 1, "key": "interest", "value": "robotics and AI"}],
            "knowledge": [],
            "research": [],
        })
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["id"], "fact:1")
        self.assertEqual(edges, [])

    def test_shared_terms_create_explained_associations(self):
        nodes, edges = build_memory_graph({
            "facts": [{"id": 1, "key": "interest", "value": "robotics AI"}],
            "knowledge": [{
                "id": 7, "topic": "Robotics", "title": "AI robotics",
                "content": "Research note", "tags": "robotics, AI",
            }],
            "research": [],
        })
        self.assertEqual(len(nodes), 2)
        self.assertEqual(len(edges), 1)
        self.assertIn("Shared terms:", edges[0]["reason"])

    def test_unrelated_records_are_not_connected(self):
        nodes, edges = build_memory_graph({
            "facts": [{"id": 1, "key": "favourite color", "value": "black"}],
            "knowledge": [{
                "id": 2, "topic": "astronomy", "title": "Exoplanets",
                "content": "Distant planets", "tags": "space",
            }],
            "research": [],
        })
        self.assertEqual(len(nodes), 2)
        self.assertEqual(edges, [])

    def test_node_positions_are_stable_between_refreshes(self):
        records = {
            "facts": [{"id": 4, "key": "hobby", "value": "drawing"}],
            "knowledge": [],
            "research": [],
        }
        first, _ = build_memory_graph(records)
        second, _ = build_memory_graph(records)
        self.assertEqual((first[0]["x"], first[0]["y"], first[0]["z"]),
                         (second[0]["x"], second[0]["y"], second[0]["z"]))

    def test_cluster_members_occupy_a_three_dimensional_volume(self):
        records = {
            "facts": [
                {"id": index, "key": f"topic {index}", "value": "robotics artificial intelligence"}
                for index in range(1, 9)
            ],
            "knowledge": [],
            "research": [],
        }
        nodes, _ = build_memory_graph(records)
        self.assertGreater(max(node["x"] for node in nodes) - min(node["x"] for node in nodes), 1.0)
        self.assertGreater(max(node["y"] for node in nodes) - min(node["y"] for node in nodes), 1.0)
        self.assertGreater(max(node["z"] for node in nodes) - min(node["z"] for node in nodes), 1.0)

    def test_empty_database_records_produce_empty_network(self):
        nodes, edges = build_memory_graph({"facts": [], "knowledge": [], "research": []})
        self.assertEqual(nodes, [])
        self.assertEqual(edges, [])


class MemoryNetworkViewTests(unittest.TestCase):
    """Projection, picking and focus logic of the 3D view (no pixels asserted)."""

    records = {
        "facts": [
            {"id": 1, "key": "interest", "value": "robotics servos"},
            {"id": 2, "key": "favourite color", "value": "black"},
        ],
        "knowledge": [{
            "id": 7, "topic": "Robotics", "title": "Robotics servos",
            "content": "Servo notes", "tags": "robotics",
        }],
        "research": [{"id": 3, "topic": "exoplanets", "summary": "distant planets"}],
    }

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        patcher = mock.patch.object(MemoryPage, "_records", lambda _self: self.records)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.page = MemoryPage()
        self.addCleanup(self.page.deleteLater)
        self.canvas = self.page.canvas
        self.canvas.resize(900, 640)
        self.canvas._project_all()

    def settle(self):
        for _ in range(12):
            self.canvas.advance(0.1)
        self.canvas._project_all()

    def test_nodes_are_painted_farthest_first(self):
        depths = [self.canvas._sz[i] for i in self.canvas._order]
        self.assertEqual(depths, sorted(depths))

    def test_nearer_points_have_larger_perspective(self):
        c = self.canvas
        c.yaw = c.pitch = 0.0
        c._world[0], c._world[1] = (0, 0, 400), (0, 0, -400)
        c._project_all()
        self.assertGreater(c._sf[0], c._sf[1])

    def test_filament_ends_lie_on_sphere_surfaces(self):
        c = self.canvas
        c._sx[0], c._sy[0], c._sr[0] = 100.0, 100.0, 12.0
        c._sx[1], c._sy[1], c._sr[1] = 500.0, 320.0, 20.0
        for bend in (-0.12, 0.0, 0.12):
            x0, y0, _, _, x2, y2 = c._curve(0, 1, bend)
            self.assertAlmostEqual(((x0 - 100) ** 2 + (y0 - 100) ** 2) ** .5, 12.0)
            self.assertAlmostEqual(((x2 - 500) ** 2 + (y2 - 320) ** 2) ** .5, 20.0)

    def test_overlapping_spheres_get_no_filament(self):
        c = self.canvas
        c._sx[0] = c._sx[1] = c._sy[0] = c._sy[1] = 100.0
        self.assertIsNone(c._curve(0, 1, 0.1))

    def test_hit_prefers_the_sphere_nearest_the_camera(self):
        c = self.canvas
        c._project_all = lambda: None
        for i in (0, 1):
            c._sx[i], c._sy[i], c._sr[i] = 300.0, 300.0, 15.0
        c._order = [0, 1] + [i for i in c._order if i > 1]
        for i in c._order[2:]:
            c._sx[i] = -5000.0
        self.assertIs(c._hit(QPointF(300, 300)), c.nodes[1])

    def test_clicking_a_filament_shows_why_the_memories_are_linked(self):
        c = self.canvas
        c._project_all = lambda: None
        a, b, bend, edge = c._links[0]
        for i in range(len(c.nodes)):
            c._sx[i], c._sy[i], c._sr[i] = -5000.0, -5000.0, 5.0
        c._sx[a], c._sy[a], c._sx[b], c._sy[b] = 100.0, 100.0, 600.0, 100.0
        x0, y0, cx, cy, x2, y2 = c._curve(a, b, bend)
        c.select_at(QPointF(.25 * x0 + .5 * cx + .25 * x2, .25 * y0 + .5 * cy + .25 * y2))
        self.assertIs(c.selected_edge, edge)
        self.assertEqual(self.page.detail_title.text(), "MEMORY CONNECTION")
        self.assertIn("Shared terms", self.page.detail_text.toPlainText())

    def test_search_focus_centres_the_matching_memory(self):
        c = self.canvas
        c.offset, c.scale = QPointF(400, -300), 2.4
        self.page.search.setText("favourite color")
        self.page._focus_search_result()
        self.settle()
        self.assertEqual(c.selected_id, "fact:2")
        i = c._index["fact:2"]
        self.assertAlmostEqual(c._sx[i], 450, delta=1)
        self.assertAlmostEqual(c._sy[i], 320, delta=1)

    def test_search_does_not_focus_a_filtered_out_memory(self):
        self.canvas.set_filter("Research")
        self.page.search.setText("favourite color")
        self.page._focus_search_result()
        self.assertIsNone(self.canvas.selected_id)

    def test_filtering_out_the_selection_clears_it(self):
        self.canvas.focus_on("fact:2")
        self.canvas.set_filter("Research")
        self.assertIsNone(self.canvas.selected_id)

    def test_filter_is_reapplied_to_refreshed_records(self):
        self.canvas.set_filter("Personal")
        nodes, edges = build_memory_graph({
            "facts": [{"id": 99, "key": "new", "value": "fresh memory"}]})
        self.canvas.set_graph(nodes, edges)
        self.assertEqual(self.canvas.visible_ids, {"fact:99"})

    def test_refresh_without_the_filtered_category_shows_everything(self):
        self.page.filter.setCurrentText("Research")
        self.records = {**type(self).records, "research": []}
        self.page.refresh()
        self.assertEqual(self.page.filter.currentText(), "All")
        self.assertIsNone(self.canvas.visible_ids)

    def test_selection_highlights_connected_memories_only(self):
        c = self.canvas
        c.focus_on("fact:1")
        self.assertEqual({c.nodes[i]["id"] for i in c._highlighted()},
                         {"fact:1", "knowledge:7"})

    def test_labels_are_hidden_until_hover_selection_or_search(self):
        c = self.canvas
        self.assertEqual(c._labelled(c._highlighted()), [])
        c.hover_id = "fact:2"
        self.assertEqual(c._labelled(c._highlighted()), [c._index["fact:2"]])

    def test_zoom_and_camera_reset(self):
        c = self.canvas
        c.yaw, c.scale, c.offset = 2.0, 3.0, QPointF(90, 90)
        c.reset_view()
        self.settle()
        self.assertEqual((c.yaw, c.scale), (c.HOME_YAW, c.HOME_ZOOM))
        self.assertEqual(c.offset, QPointF(0, 0))

    def test_animation_timer_stops_when_hidden(self):
        self.page.show()
        self.app.processEvents()
        self.assertTrue(self.canvas._timer.isActive())
        self.page.hide()
        self.assertFalse(self.canvas._timer.isActive())


if __name__ == "__main__":
    unittest.main()
