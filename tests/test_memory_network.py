"""Regression tests for evidence-based neural memory graph construction."""
import unittest

from desktop.memory_network import build_memory_graph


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


if __name__ == "__main__":
    unittest.main()
