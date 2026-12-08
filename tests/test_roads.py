"""Checks for the road topology tool, the road graph and the core/minor layers."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from click.testing import CliRunner
from shapely.geometry import LineString, Point, box

from aftdb.roadgraph import RoadGraph, node_refs, read_rows
from aftdb.terrain import COLUMNS as TERRAIN_COLUMNS
from aftdb.roads import (
    EDGE_SCHEMA,
    NODE_SCHEMA,
    tidy_edges,
    tidy_nodes,
    write_geoparquet,
)
from scripts.preprocess.road_layers import main as write_layers

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/road_topology/build/road_topology"


def osm_xml(path, coordinates, ways):
    nodes = "".join(
        f'<node id="{ref}" lon="{lon}" lat="{lat}" version="1"/>'
        for ref, (lon, lat) in coordinates.items()
    )
    body = "".join(
        f'<way id="{ref}" version="1">' + "".join(f'<nd ref="{n}"/>' for n in refs)
        + "".join(f'<tag k="{k}" v="{v}"/>' for k, v in tags.items()) + "</way>"
        for ref, refs, tags in ways
    )
    path.write_text(f'<osm version="0.6">{nodes}{body}</osm>')


@unittest.skipUnless(
    TOOL.is_file() and shutil.which("osmium"), "tools/road_topology is not built"
)
class RoadTopologyToolTests(unittest.TestCase):
    def build(self, root, coordinates, ways):
        xml, osm = root / "roads.osm", root / "roads.osm.pbf"
        osm_xml(xml, coordinates, ways)
        # The tool reads PBF only.
        subprocess.run(["osmium", "cat", str(xml), "-o", str(osm)], check=True,
                       capture_output=True)
        countries = root / "countries.gpkg"
        gpd.GeoDataFrame(
            {"Country": ["Zambia"], "DsgAttr03": ["ZMB"]},
            geometry=[box(-1, -13, 29, 1)], crs=4326,
        ).to_file(countries)
        raw_edges, raw_nodes = root / "raw_edges.parquet", root / "raw_nodes.parquet"
        subprocess.run([str(TOOL), str(osm), str(raw_edges), str(raw_nodes)], check=True,
                       capture_output=True)
        edges, nodes = root / "edges.parquet", root / "nodes.parquet"
        scope = root / "scope.json"
        scope.write_text(json.dumps({"include_parts": []}))
        subprocess.run(
            [sys.executable, str(ROOT / "scripts/preprocess/road_topology_countries.py"),
             "--edges", str(raw_edges), "--nodes", str(raw_nodes), "--countries", str(countries),
             "--scope", str(scope),
             "--output-edges", str(edges), "--output-nodes", str(nodes)],
            check=True, capture_output=True,
        )
        return gpd.read_parquet(edges), gpd.read_parquet(nodes)

    def test_shared_nodes_connect_but_grade_separated_crossing_does_not(self):
        coordinates = {1: (28.0, -12.0), 2: (28.1, -12.0), 3: (28.2, -12.0),
                       4: (28.1, -12.1), 5: (28.1, -11.9), 6: (28.1, -12.0),
                       7: (28.3, -12.1)}
        primary = {"highway": "primary"}
        ways = [(10, [1, 2, 3], primary), (20, [4, 2, 5], primary), (30, [6, 7], primary)]
        with tempfile.TemporaryDirectory() as directory:
            edges, nodes = self.build(Path(directory), coordinates, ways)
        self.assertEqual((len(edges), len(nodes)), (5, 7))
        self.assertEqual(set(edges.from_iso_a3), {"ZMB"})
        self.assertTrue((edges.length_m > 0).all())
        self.assertEqual(sum((edges.from_id == "road_n2") | (edges.to_id == "road_n2")), 4)
        self.assertEqual(sum((edges.from_id == "road_n6") | (edges.to_id == "road_n6")), 1)
        points = nodes.set_index("id").geometry
        for edge in edges.itertuples():
            self.assertEqual(edge.geometry.coords[0], points[edge.from_id].coords[0])
            self.assertEqual(edge.geometry.coords[-1], points[edge.to_id].coords[0])

    def test_repeated_visits_and_zero_length_pieces(self):
        coordinates = {1: (0, 0), 2: (1, 0), 3: (0, 0), 4: (0, 0), 5: (1, 0)}
        tags = {"highway": "residential"}
        ways = [(99, [1, 2, 1, 2, 1], tags), (100, [3, 4, 5], tags), (101, [4, 4], tags)]
        with tempfile.TemporaryDirectory() as directory:
            edges, nodes = self.build(Path(directory), coordinates, ways)
        repeated = edges[edges.osm_way_id == 99].sort_values("segment_id")
        self.assertEqual(list(zip(repeated.from_id, repeated.to_id)),
                         [("road_n1", "road_n2"), ("road_n2", "road_n1")] * 2)
        self.assertEqual(repeated.id.tolist(), [f"road_w99_{i}" for i in range(4)])
        short = edges[edges.osm_way_id == 100]
        self.assertEqual(list(zip(short.from_id, short.to_id)), [("road_n4", "road_n5")])
        self.assertNotIn("road_n3", set(nodes.id))

    def test_derived_attributes(self):
        coordinates = {1: (28.0, -12.0), 2: (28.1, -12.0), 3: (28.2, -12.0), 4: (28.3, -12.0)}
        ways = [
            (1, [1, 2], {"highway": "trunk"}),
            (2, [2, 3], {"highway": "track", "surface": "unpaved", "lanes": "12"}),
            (3, [3, 4], {"highway": "secondary_link", "surface": "dirt", "bridge": "yes"}),
        ]
        with tempfile.TemporaryDirectory() as directory:
            edges, _ = self.build(Path(directory), coordinates, ways)
        edges = edges.set_index("osm_way_id")
        self.assertEqual(edges.loc[1, ["paved", "material", "lanes", "asset_type"]].tolist(),
                         [True, "asphalt", 2, "road_paved"])
        # "unpaved" is priced as gravel; over 8 lanes is a tagging error.
        self.assertEqual(edges.loc[2, ["paved", "material", "lanes"]].tolist(),
                         [False, "gravel", 1])
        self.assertEqual(edges.loc[3, ["tag_highway", "material", "asset_type"]].tolist(),
                         ["secondary", "dirt", "road_bridge"])


class RoadGraphTests(unittest.TestCase):
    def graph(self, edges, weight=None):
        return RoadGraph(node_refs(edges.from_id.to_numpy()), node_refs(edges.to_id.to_numpy()),
                         edges.length_m.to_numpy() if weight is None else weight,
                         np.arange(len(edges)))

    def test_paths_to_the_nearest_source_share_their_tree(self):
        edges = pd.DataFrame({"from_id": ["road_n1", "road_n2", "road_n3", "road_n2", "road_n7"],
                              "to_id": ["road_n2", "road_n3", "road_n4", "road_n5", "road_n8"],
                              "length_m": [1.0, 1.0, 1.0, 1.0, 1.0]})
        graph = self.graph(edges)
        _, predecessors = graph.search(graph.codes([1]))
        rows = graph.tree_rows(predecessors, graph.codes([4, 5, 8]))
        self.assertEqual(sorted(rows), [0, 1, 2, 3])
        self.assertEqual(list(graph.path_rows(predecessors, graph.codes([4])[0])), [2, 1, 0])
        labels = graph.components()
        self.assertEqual(len(np.unique(labels)), 2)
        self.assertEqual(graph.codes([99])[0], -1)

    def test_route_takes_the_cheapest_path_within_the_limit(self):
        edges = pd.DataFrame({"from_id": ["road_n1", "road_n2", "road_n1", "road_n3"],
                              "to_id": ["road_n2", "road_n3", "road_n3", "road_n4"],
                              "length_m": [1.0, 1.0, 5.0, 1.0]})
        graph = self.graph(edges)
        source, target, absent = graph.codes([1, 4, 9])
        paths = graph.route(source, [target, absent], limit=10)
        self.assertEqual(list(paths[0]), [0, 1, 3])
        self.assertEqual(len(paths[1]), 0)
        self.assertEqual(len(graph.route(source, [target], limit=2)[0]), 0)

    def test_read_rows_by_position_across_row_groups(self):
        frame = gpd.GeoDataFrame({"id": list("abcde")},
                                 geometry=[Point(i, i) for i in range(5)], crs=4326)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "f.parquet"
            frame.to_parquet(path, row_group_size=2)
            self.assertEqual(read_rows(path, [4, 0, 3]).id.tolist(), ["a", "d", "e"])
            self.assertTrue(read_rows(path, []).empty)


def topology(root):
    """A tiny topology: a primary road a-b-c, a track c-d and an isolated track e-f."""
    lines = {"main1": ("a", "b", (0, 0), (1, 0), "primary"),
             "main2": ("b", "c", (1, 0), (2, 0), "primary"),
             "track": ("c", "d", (2, 0), (3, 0), "track"),
             "lone": ("e", "f", (5, 5), (6, 5), "track")}
    edges = gpd.GeoDataFrame(
        {"id": list(lines), "from_id": [f"road_n{v[0]}" for v in lines.values()],
         "to_id": [f"road_n{v[1]}" for v in lines.values()],
         "osm_way_id": [1, 1, 2, 3], "segment_id": [0, 1, 0, 0],
         "from_iso_a3": "AAA", "to_iso_a3": "AAA",
         "tag_highway": [v[4] for v in lines.values()], "tag_surface": None,
         "tag_bridge": None, "tag_maxspeed": ["50", None, "signals", None],
         "tag_lanes": ["2", None, "1;2", None], "bridge": False,
         "paved": [True, True, False, False], "material": ["asphalt", "asphalt", "gravel", "gravel"],
         "lanes": np.array([2, 2, 1, 1], dtype="int32"),
         "asset_type": ["road_paved", "road_paved", "road_unpaved", "road_unpaved"],
         "length_m": [1.0, 1.0, 1.0, 1.0]},
        geometry=[LineString([v[2], v[3]]) for v in lines.values()], crs=4326,
    )
    nodes = gpd.GeoDataFrame(
        {"id": [f"road_n{n}" for n in "abcdef"], "iso_a3": "AAA"},
        geometry=[Point(x, y) for x, y in [(0, 0), (1, 0), (2, 0), (3, 0), (5, 5), (6, 5)]],
        crs=4326,
    )
    edges.to_parquet(root / "edges.parquet")
    nodes.to_parquet(root / "nodes.parquet")
    return edges, nodes


class RoadLayerTests(unittest.TestCase):
    def test_core_and_minor_are_disjoint_and_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            edges, nodes = topology(root)
            core = tidy_edges(edges.iloc[:2].copy(), "20260928")
            core["component"] = pd.array([0, 0], dtype="Int64")
            core_nodes = tidy_nodes(nodes.iloc[:3].copy(), "20260928")
            write_geoparquet(core, root / "core_edges.parquet", EDGE_SCHEMA)
            write_geoparquet(core_nodes, root / "core_nodes.parquet", NODE_SCHEMA)
            (root / "planet.json").write_text(json.dumps({"countries": []}))
            terrain = pd.DataFrame({"id": edges.id, **{c: np.float32(1.5) for c in TERRAIN_COLUMNS}})
            terrain.to_parquet(root / "terrain.parquet", index=False)
            result = CliRunner().invoke(write_layers, [
                "--core-edges", str(root / "core_edges.parquet"),
                "--core-nodes", str(root / "core_nodes.parquet"),
                "--topology-edges", str(root / "edges.parquet"),
                "--topology-nodes", str(root / "nodes.parquet"),
                "--planet-manifest", str(root / "planet.json"),
                "--terrain", str(root / "terrain.parquet"),
                "--osm-snapshot", "20260928",
                "--output-edges-dataset", str(root / "africa_roads_edges"),
                "--output-nodes-dataset", str(root / "africa_roads_nodes"),
                "--output-network", str(root / "network.gpkg"),
                "--output-report", str(root / "report.json"),
            ])
            self.assertEqual(result.exit_code, 0, (result.output, result.exception))
            report = json.loads((root / "report.json").read_text())
            self.assertEqual(report["errors"], [])
            self.assertEqual((report["core"]["edges"], report["minor"]["edges"]), (2, 2))
            self.assertEqual((report["core"]["nodes"], report["minor"]["nodes"]), (3, 3))
            # One dataset, both layers, one schema; minor needs no extra joins.
            table = pq.read_table(root / "africa_roads_edges")
            self.assertEqual(sorted(set(table["layer"].to_pylist())), ["core", "minor"])
            frame = table.to_pandas()
            minor = frame[frame.layer == "minor"]
            self.assertTrue(minor.component.isna().all())
            self.assertTrue(minor.replacement_median_usd.isna().all())
            self.assertEqual(sorted(minor.id), ["lone", "track"])
            self.assertTrue((minor.terrain_slope_mean_deg == 1.5).all())
            self.assertEqual(set(minor.surface_source), {"class default"})
            all_nodes = set(pq.read_table(root / "africa_roads_nodes")["id"].to_pylist())
            self.assertTrue(set(frame.from_id) | set(frame.to_id) <= all_nodes)
            self.assertEqual(frame.set_index("id").tag_maxspeed.isna().tolist(),
                             [False, True, True, True])
            self.assertEqual(len(gpd.read_file(root / "network.gpkg", layer="edges")), 2)


if __name__ == "__main__":
    unittest.main()
