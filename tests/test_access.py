"""Unit checks for facility access (aftdb.access) and corridor routing helpers."""

import unittest

import geopandas as gpd
import pandas as pd
from shapely.geometry import LineString, Point, box

from aftdb.access import (
    SparseGraph,
    access_roads,
    match_airports,
    match_areas,
    preferred_access,
)
from aftdb.corridors import exclude_rows, route_legs


class AccessTests(unittest.TestCase):
    def setUp(self):
        # A 0.02 deg (~2.2 km) square aerodrome at the origin.
        self.area = box(-0.01, -0.01, 0.01, 0.01)
        self.edges = gpd.GeoDataFrame(
            {
                "id": ["in1", "cross", "near", "far"],
                "from_id": ["a", "b", "d", "f"],
                "to_id": ["a2", "c", "e", "g"],
                "osm_way_id": [1, 2, 3, 4],
                "length_m": [100.0, 3000.0, 500.0, 500.0],
            },
            geometry=[
                LineString([(0, 0), (0.005, 0)]),  # airside, entirely inside
                LineString([(0.005, 0.005), (0.03, 0.005)]),  # crosses the boundary
                LineString([(0.0115, -0.005), (0.0115, 0.005)]),  # ~165 m outside
                LineString([(0.05, 0), (0.06, 0)]),  # far away
            ],
            crs=4326,
        )

    def test_access_roads_cross_or_approach_the_boundary(self):
        roads = access_roads(self.area, Point(0, 0), self.edges)
        self.assertEqual(sorted(roads.osm_way_id), [2, 3])
        crossing = roads[roads.osm_way_id == 2].iloc[0]
        # The access node is the way's node nearest the anchor (inside the area).
        self.assertEqual(crossing.node, "b")

    def test_crossing_roads_are_preferred(self):
        roads = access_roads(self.area, Point(0, 0), self.edges)
        self.assertEqual(dict(zip(roads.osm_way_id, roads.crosses)), {2: True, 3: False})
        self.assertEqual(preferred_access(roads).osm_way_id.tolist(), [2])
        self.assertEqual(preferred_access(roads[~roads.crosses]).osm_way_id.tolist(), [3])

    def test_long_segments_passing_near_are_not_access_roads(self):
        # One segment touching the area whose ends are both ~110 km away.
        edges = gpd.GeoDataFrame(
            {"id": ["long"], "from_id": ["p"], "to_id": ["q"], "osm_way_id": [9],
             "length_m": [222000.0]},
            geometry=[LineString([(-1.0, 0.0105), (1.0, 0.0105)])],
            crs=4326,
        )
        self.assertTrue(access_roads(self.area, Point(0, 0), edges).empty)

    def test_sparse_graph_paths_from_nearest_source(self):
        edges = pd.DataFrame(
            {
                "id": ["e1", "e2", "e3"],
                "from_id": ["x", "y", "z"],
                "to_id": ["y", "z", "w"],
                "length_m": [10.0, 10.0, 10.0],
            }
        )
        graph = SparseGraph(edges)
        distance, predecessors, _ = graph.nearest_sources(["w"], limit=100)
        self.assertEqual(graph.path_edges(predecessors, "x"), ["e1", "e2", "e3"])
        distance, _, _ = graph.nearest_sources(["w"], limit=15)
        self.assertFalse(distance[graph.vertex["x"]] < float("inf"))

    def test_airport_matching_prefers_the_iata_tag(self):
        areas = gpd.GeoDataFrame(
            {"osm_id": ["w1", "w2"], "kind": ["aerodrome", "aerodrome"],
             "iata": [None, "ABC"], "icao": [None, None], "name": ["x", "y"]},
            geometry=[box(-0.01, -0.01, 0.01, 0.01), box(0.02, 0.02, 0.04, 0.04)],
            crs=4326,
        )
        airports = gpd.GeoDataFrame(
            {"id": ["airport_ABC"], "iata_code": ["ABC"]}, geometry=[Point(0, 0)], crs=4326
        )
        match = match_airports(airports, areas).iloc[0]
        self.assertEqual((match.area_osm_id, match.match), ("w2", "iata"))

    def test_port_matching_contains_then_nearest(self):
        areas = gpd.GeoDataFrame(
            {"osm_id": ["p1"], "kind": ["port_area"]},
            geometry=[box(0, 0, 0.01, 0.01)],
            crs=4326,
        )
        ports = gpd.GeoDataFrame(
            {"id": ["in", "near", "far"]},
            geometry=[Point(0.005, 0.005), Point(0.015, 0.005), Point(0.1, 0.1)],
            crs=4326,
        )
        result = match_areas(ports, areas, 2000).set_index("id").match
        self.assertEqual(result.to_dict(), {"in": "contains", "near": "nearest", "far": None})


class CorridorTests(unittest.TestCase):
    def test_route_legs_takes_the_cheapest_path_within_the_limit(self):
        edges = pd.DataFrame(
            {"id": ["a", "b", "c", "d"], "from_id": ["1", "2", "1", "3"],
             "to_id": ["2", "3", "3", "4"], "cost": [1.0, 1.0, 5.0, 1.0]}
        )
        self.assertEqual(
            route_legs(edges, [("1", "4"), ("1", "9")], [10, 10]), [["a", "b", "d"], []]
        )
        self.assertEqual(route_legs(edges, [("1", "4")], [2]), [[]])

    def test_row_exclusions_are_guarded(self):
        waypoints = pd.DataFrame(
            {"corridor_name": ["C", "C"], "start_location": ["A", "B"],
             "end_location": ["B", "C"]}
        )
        exclusion = {"workbook": "w.xlsx", "row": 3, "corridor_name": "C",
                     "start_location": "B", "end_location": "C"}
        self.assertEqual(len(exclude_rows(waypoints, [exclusion], "w.xlsx")), 1)
        with self.assertRaises(ValueError):
            exclude_rows(waypoints, [{**exclusion, "end_location": "X"}], "w.xlsx")


if __name__ == "__main__":
    unittest.main()
