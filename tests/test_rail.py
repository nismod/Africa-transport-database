"""Unit checks for rail repairs in aftdb.rail."""

import unittest

import geopandas as gpd
from shapely.geometry import LineString, Point

from aftdb.rail import (
    RailGraph,
    add_authored_connectors,
    delete_base_edges,
    join_dangling_ends,
    set_line_status,
)


def network():
    # A main line along the equator and a branch whose end stops ~110 m short
    # of it mid-span (a T-junction that node-to-node joins never close).
    edges = gpd.GeoDataFrame(
        {
            "oid": [1, 2],
            "source": [10, 20],
            "target": [11, 21],
            "line": ["main", "branch"],
            "status": ["open", "proposed"],
            "length": [1000.0, 500.0],
        },
        geometry=[
            LineString([(0, 0), (0.01, 0)]),
            LineString([(0.005, 0.005), (0.005, 0.001)]),
        ],
        crs=4326,
    )
    nodes = gpd.GeoDataFrame(
        {"oid": [10, 11, 20, 21]},
        geometry=[Point(0, 0), Point(0.01, 0), Point(0.005, 0.005), Point(0.005, 0.001)],
        crs=4326,
    )
    return edges, nodes


class RailRepairTests(unittest.TestCase):
    def test_dangling_end_is_joined_to_the_nearest_edge_mid_span(self):
        edges, nodes = network()
        graph = RailGraph(edges, nodes)
        joins = join_dangling_ends(graph, {21}, metres=300)
        self.assertEqual(len(joins), 1)
        self.assertAlmostEqual(joins[0]["length_m"], 110.6, delta=1)
        result = graph.current_edges()
        # Main line split in two, plus the branch and one connector.
        self.assertEqual(len(result), 4)
        self.assertEqual(len({graph.components.find(n) for n in (10, 11, 20, 21)}), 1)
        self.assertEqual(set(result[result.oid > 2].line), {"main", "branch"})

    def test_join_respects_threshold_and_ignores_own_component(self):
        edges, nodes = network()
        graph = RailGraph(edges, nodes)
        self.assertEqual(join_dangling_ends(graph, {21}, metres=50), [])
        self.assertEqual(join_dangling_ends(graph, {20}, metres=300), [])

    def test_authored_connector_must_touch_the_network(self):
        edges, nodes = network()
        graph = RailGraph(edges, nodes)
        joins = add_authored_connectors(
            graph, [{"from": [0.005, 0.001], "to": [0.005, 0.0], "line": "branch"}]
        )
        self.assertEqual(joins[0]["kind"], "authored connector")
        with self.assertRaises(ValueError):
            add_authored_connectors(graph, [{"from": [1, 1], "to": [0, 0]}])

    def test_base_edge_deletion_and_status_edits_are_guarded(self):
        edges, _ = network()
        kept = delete_base_edges(
            edges, [{"line": "branch", "ids": [2], "expected_length": 500.0}]
        )
        self.assertEqual(kept.oid.tolist(), [1])
        with self.assertRaises(ValueError):
            delete_base_edges(
                edges, [{"line": "main", "ids": [2], "expected_length": 500.0}]
            )
        edited = set_line_status(
            edges, [{"line": "branch", "expected": ["proposed"], "value": "planned"}]
        )
        self.assertEqual(edited.status.tolist(), ["open", "planned"])
        with self.assertRaises(ValueError):
            set_line_status(
                edges, [{"line": "main", "expected": ["disused"], "value": "x"}]
            )


if __name__ == "__main__":
    unittest.main()
