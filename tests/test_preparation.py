"""Checks for archive preservation and OSM topology at shared crossings."""

import json
import os
import tempfile
import unittest
from pathlib import Path

import geopandas as gpd
import pandas as pd
from click.testing import CliRunner
from shapely.geometry import LineString, Point, Polygon, box

from aftdb.utils import components, create_network_from_nodes_and_edges
from scripts.preprocess import osm_road_network as osm_converter
from scripts.preprocess.airport_network import main as build_airports
from scripts.preprocess.apply_manual_edits import apply_patches
from scripts.preprocess.osm_road_network import main as build_roads
from scripts.preprocess.osm_road_references import main as count_road_references
from scripts.preprocess.rail_data_cleaning import restore_missing_endpoint_nodes
from scripts.preprocess.road_connectivity import (
    read_selected_geoparquet,
    select_country_roads,
)
from scripts.preprocess.road_country_cache import main as partition_roads
from scripts.preprocess.road_country_codes import convert
from scripts.preprocess.RoadAdjustments import main as adjust_roads
from tools.stage_preparation import stage


def write_scope_and_boundaries(root, countries):
    """A scope file with no extra parts and box boundaries {iso3: (name, bbox)}."""
    (root / "scope.json").write_text(json.dumps({"include_parts": []}))
    gpd.GeoDataFrame(
        {"Country": [name for name, _ in countries.values()],
         "DsgAttr03": list(countries)},
        geometry=[box(*bbox) for _, bbox in countries.values()],
        crs=4326,
    ).to_file(root / "boundaries.gpkg")
    return ["--scope", str(root / "scope.json"),
            "--boundaries", str(root / "boundaries.gpkg")]

class PreparationTests(unittest.TestCase):
    def test_snkit_linker_preserves_parent_geometry_and_adds_expected_connection(self):
        nodes = gpd.GeoDataFrame({"id": ["port"]}, geometry=[Point(1, 1)], crs=3395)
        edges = gpd.GeoDataFrame(
            {"name": ["river"]}, geometry=[LineString([(0, 0), (2, 0)])], crs=3395
        )
        original = edges.geometry.to_wkb().tolist()
        linked = create_network_from_nodes_and_edges(
            nodes, edges, "probe", snap_distance=1
        )
        self.assertEqual(edges.geometry.to_wkb().tolist(), original)
        self.assertEqual(len(linked.edges), 3)
        self.assertAlmostEqual(linked.edges.length.sum(), 3.0)
        self.assertTrue(
            linked.nodes.geometry.apply(lambda p: p.equals(Point(1, 0))).any()
        )

    def test_snkit_named_osm_cuts_preserve_repeated_visits_and_zero_length_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            countries = Path(directory) / "countries.geojson"
            gpd.GeoDataFrame(
                {"ADM0_A3": ["AAA"]},
                geometry=[Polygon([(-5, -5), (5, -5), (5, 5), (-5, 5)])],
                crs=4326,
            ).to_file(countries)
            osm_converter.initialize_worker(str(countries), [1, 2, 4])
            tags = {
                "highway": "residential",
                "surface": None,
                "bridge": None,
                "maxspeed": None,
                "lanes": None,
            }
            edges, nodes = osm_converter.convert_batch(
                [
                    (99, [(1, 0, 0), (2, 1, 0), (1, 0, 0), (2, 1, 0), (1, 0, 0)], tags),
                    (100, [(3, 0, 0), (4, 0, 0), (5, 1, 0)], tags),
                ]
            )
            repeated = [e for e in edges if e["osm_way_id"] == 99]
            self.assertEqual(
                [(e["from_id"], e["to_id"]) for e in repeated],
                [("road_n1", "road_n2"), ("road_n2", "road_n1")] * 2,
            )
            self.assertEqual(
                [e["id"] for e in repeated], [f"road_w99_{i}" for i in range(4)]
            )
            short = [e for e in edges if e["osm_way_id"] == 100]
            self.assertEqual(
                [(e["from_id"], e["to_id"]) for e in short], [("road_n4", "road_n5")]
            )
            self.assertNotIn("road_n3", {n["id"] for n in nodes})
            # The same plateau with multiple distinct cuts is not expressible
            # safely through snkit's measure-only locations yet. It must fail
            # instead of changing the positive segment's endpoint by batch order.
            with self.assertRaisesRegex(ValueError, "equal-measure OSM cuts"):
                osm_converter.initialize_worker(str(countries), [8, 6])
                osm_converter.convert_batch(
                    [
                        (98, [(6, 0, 0), (20, 0, 1)], tags),
                        (99, [(10, 0, 0), (8, 0, 0), (6, 0, 0), (4, 1, 0)], tags),
                    ]
                )

    def test_snkit_components_preserve_custom_ids_and_empty_edge_graphs(self):
        nodes = gpd.GeoDataFrame(
            {"node_id": ["isolated-a", "isolated-b"]},
            geometry=[Point(0, 0), Point(1, 1)],
            index=[20, 40],
            crs=4326,
        )
        edges = gpd.GeoDataFrame(
            {"from_node": pd.Series(dtype=str), "to_node": pd.Series(dtype=str)},
            geometry=[],
            crs=4326,
        )
        geometry = nodes.geometry.to_wkb().tolist()
        edges, nodes = components(
            edges,
            nodes,
            node_id_column="node_id",
            from_node_column="from_node",
            to_node_column="to_node",
        )
        self.assertEqual(nodes.node_id.tolist(), ["isolated-a", "isolated-b"])
        self.assertEqual(nodes.geometry.to_wkb().tolist(), geometry)
        self.assertEqual(nodes.component.nunique(), 2)
        self.assertEqual(nodes.index.tolist(), [20, 40])
        self.assertTrue(edges.empty)

    def test_manual_edits_guard_geometry_and_values_and_preserve_input(self):
        import shapely

        original = gpd.GeoDataFrame(
            {"id": ["railn_1"], "facility": [None]}, geometry=[Point(1, 2)], crs=4326
        )
        patch = {
            "id": "railn_1",
            "field": "facility",
            "expected": None,
            "value": "port (dry)",
            "geometry_wkb_hex": shapely.to_wkb(Point(1, 2), hex=True),
        }
        edited = apply_patches(original, [patch])
        self.assertIsNone(original.facility.iloc[0])
        self.assertEqual(edited.facility.iloc[0], "port (dry)")
        pd.testing.assert_frame_equal(apply_patches(edited, [patch]), edited)
        conflict = original.copy()
        conflict.loc[0, "facility"] = "airport"
        with self.assertRaisesRegex(ValueError, "value conflict"):
            apply_patches(conflict, [patch])
        conflict = original.copy()
        conflict.loc[0, "geometry"] = Point(3, 4)
        with self.assertRaisesRegex(ValueError, "geometry conflict"):
            apply_patches(conflict, [patch])

    def test_curated_airport_addition_preserves_lad_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pd.DataFrame(
                {
                    "Orig": ["LAD", "ADD"],
                    "Name": ["Luanda", "Addis"],
                    "Country Name": ["Angola", "Ethiopia"],
                    "Airport1Longitude": [13, 38],
                    "Airport1Latitude": [-9, 9],
                    "TotalSeats": [100, 200],
                }
            ).to_csv(root / "locations.csv", index=False)
            gpd.GeoDataFrame(
                {"Orig": ["LAD"], "Dest": ["ADD"], "TotalSeats": [100]},
                geometry=[LineString([(13, -9), (38, 9)])],
                crs=4326,
            ).to_file(root / "flows.gpkg")
            gpd.GeoDataFrame(
                {
                    "id": [1, 2, 3],
                    "iata_code": ["LAD", "ADD", "NBJ"],
                    "name": ["Luanda", "Addis", "New Luanda"],
                    "type": ["large_airport"] * 3,
                },
                geometry=[Point(13, -9), Point(38, 9), Point(13.5, -9.05)],
                crs=4326,
            ).to_file(root / "reference.gpkg")
            (root / "edits.json").write_text(
                json.dumps(
                    {
                        "add_airports": [
                            {"iata_code": "NBJ", "country": "Angola", "iso3": "AGO"}
                        ]
                    }
                )
            )
            result = CliRunner().invoke(
                build_airports,
                [
                    "--locations",
                    str(root / "locations.csv"),
                    "--flows",
                    str(root / "flows.gpkg"),
                    "--ourairports",
                    str(root / "reference.gpkg"),
                    "--legacy-edits",
                    str(root / "edits.json"),
                    "--output-network",
                    str(root / "out.gpkg"),
                ]
                + write_scope_and_boundaries(
                    root,
                    {"AGO": ("Angola", (11, -18, 24, -4)),
                     "ETH": ("Ethiopia", (33, 3, 48, 15))},
                ),
            )
            self.assertEqual(result.exit_code, 0, result.output)
            nodes = gpd.read_file(root / "out.gpkg", layer="nodes")
            edges = gpd.read_file(root / "out.gpkg", layer="edges")
            self.assertEqual(set(nodes.Orig), {"LAD", "ADD", "NBJ"})
            self.assertEqual(edges.from_id.tolist(), ["airport_LAD"])
            self.assertFalse(edges.to_id.eq("airport_NBJ").any())

    def test_streamed_road_read_preserves_selected_rows_and_crs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "roads.parquet"
            source = gpd.GeoDataFrame(
                {"id": ["a", "b", "c"], "tag": [None, "track", "primary"]},
                geometry=[Point(1, 2), Point(3, 4), Point(5, 6)],
                crs=4326,
            )
            source.to_parquet(path)
            actual = read_selected_geoparquet(path, "id", ["c", "a", "absent"])
            pd.testing.assert_frame_equal(
                actual.reset_index(drop=True),
                source.iloc[[0, 2]].reset_index(drop=True),
            )
            self.assertEqual(actual.crs, source.crs)
            empty = read_selected_geoparquet(path, "id", [])
            self.assertTrue(empty.empty)
            self.assertEqual(empty.crs, source.crs)

    def test_road_selection_keeps_poi_paths_and_minor_only_components(self):
        roads = pd.DataFrame(
            {
                "id": [
                    "main",
                    "access",
                    "unused_branch",
                    "minor1",
                    "minor2",
                    "unneeded",
                    "other_main",
                    "longer",
                ],
                "from_id": ["a", "b", "c", "d", "e", "g", "i", "a"],
                "to_id": ["b", "c", "z", "e", "f", "h", "j", "c"],
                "length_m": [1, 1, 1, 1, 1, 1, 1, 10],
                "tag_highway": [
                    "primary",
                    "residential",
                    "residential",
                    "residential",
                    "residential",
                    "residential",
                    "primary",
                    "residential",
                ],
            },
            index=[10, 12, 14, 20, 21, 30, 40, 50],
        )
        selected = select_country_roads(roads, ["c", "d"], ["primary"])
        self.assertEqual(set(selected), {"main", "access", "minor1", "minor2"})

    def test_airport_build_includes_islands_and_refines_source_coordinates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pd.DataFrame(
                {
                    "Orig": ["SEZ", "ZSE", "CDG"],
                    "Name": ["Old Seychelles", "Old Reunion", "Paris"],
                    "Country Name": ["Seychelles", "Reunion", "France"],
                    "Airport1Longitude": [55.5, 55.4, 2.5],
                    "Airport1Latitude": [-4.6, -21.3, 49],
                    "TotalSeats": [100, 200, 300],
                }
            ).to_csv(root / "locations.csv", index=False)
            gpd.GeoDataFrame(
                {
                    "Orig": ["SEZ", "ZSE"],
                    "Dest": ["ZSE", "CDG"],
                    "TotalSeats": [100, 200],
                },
                geometry=[
                    LineString([(55, -4), (55, -21)]),
                    LineString([(55, -21), (2, 49)]),
                ],
                crs=4326,
            ).to_file(root / "flows.gpkg")
            gpd.GeoDataFrame(
                {
                    "id": [1, 2],
                    "iata_code": ["SEZ", "ZSE"],
                    "name": ["Updated Seychelles", "Updated Reunion"],
                    "type": ["large_airport", "medium_airport"],
                },
                geometry=[Point(55.5218, -4.67434), Point(55.42251, -21.31936)],
                crs=4326,
            ).to_file(root / "ourairports.gpkg")
            result = CliRunner().invoke(
                build_airports,
                [
                    "--locations",
                    str(root / "locations.csv"),
                    "--flows",
                    str(root / "flows.gpkg"),
                    "--ourairports",
                    str(root / "ourairports.gpkg"),
                    "--output-network",
                    str(root / "network.gpkg"),
                ]
                + write_scope_and_boundaries(
                    root,
                    {"SYC": ("Seychelles", (55, -5, 56, -4)),
                     "REU": ("Reunion", (55, -22, 56, -20))},
                ),
            )
            self.assertEqual(result.exit_code, 0, (result.output, result.exception))
            nodes = gpd.read_file(root / "network.gpkg", layer="nodes")
            edges = gpd.read_file(root / "network.gpkg", layer="edges")
            self.assertEqual(set(nodes.iso3), {"SYC", "REU"})
            self.assertEqual(set(nodes.Orig), {"SEZ", "ZSE"})
            self.assertEqual(len(edges), 1)
            self.assertEqual(
                nodes.loc[nodes.Orig == "SEZ"].geometry.iloc[0],
                Point(55.5218, -4.67434),
            )

    def test_road_adjustment_merges_names_and_retains_new_corridor_nodes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            edges = gpd.GeoDataFrame(
                {
                    "id": ["e1", "e2"],
                    "from_id": ["a", "b"],
                    "to_id": ["b", "c"],
                    "osm_way_id": [1, 2],
                    "from_iso_a3": ["ZMB"] * 2,
                    "to_iso_a3": ["ZMB"] * 2,
                    "tag_highway": ["primary"] * 2,
                    "tag_surface": ["asphalt"] * 2,
                    "tag_bridge": ["no"] * 2,
                    "tag_maxspeed": ["60"] * 2,
                    "tag_lanes": ["2"] * 2,
                    "bridge": [False] * 2,
                    "paved": [True] * 2,
                    "material": ["asphalt"] * 2,
                    "lanes": [2] * 2,
                    "length_m": [1000.0] * 2,
                    "asset_type": ["road_paved"] * 2,
                    "corridor_name": ["Lobito Corridor"] * 2,
                },
                geometry=[
                    LineString([(28, -12), (28.1, -12)]),
                    LineString([(28.1, -12), (28.2, -12)]),
                ],
                crs=4326,
            )
            nodes = gpd.GeoDataFrame(
                {"id": ["a", "b", "c"], "iso_a3": ["ZMB"] * 3},
                geometry=[Point(28, -12), Point(28.1, -12), Point(28.2, -12)],
                crs=4326,
            )
            edges.to_parquet(root / "lobito.parquet")
            edges.iloc[:0].to_parquet(root / "empty.parquet")
            main_edges = edges.iloc[:1].copy()
            main_edges["corridor_name"] = "Main corridor"
            main_edges.to_parquet(root / "main.parquet")
            nodes.iloc[:2].to_parquet(root / "main_nodes.parquet")
            nodes.to_parquet(root / "original_nodes.parquet")
            args = ["--lobito-edges", str(root / "lobito.parquet")]
            for corridor in ("ta", "tsh", "ns", "mdg"):
                args += [f"--{corridor}-edges", str(root / "empty.parquet")]
            args += [
                "--road-edges",
                str(root / "main.parquet"),
                "--road-nodes",
                str(root / "main_nodes.parquet"),
                "--additional-road-nodes",
                str(root / "original_nodes.parquet"),
                "--output-edges",
                str(root / "edges.parquet"),
                "--output-nodes",
                str(root / "nodes.parquet"),
                "--output-network",
                str(root / "network.gpkg"),
            ]
            result = CliRunner().invoke(adjust_roads, args)
            self.assertEqual(result.exit_code, 0, (result.output, result.exception))
            actual_edges, actual_nodes = (
                gpd.read_parquet(root / "edges.parquet"),
                gpd.read_parquet(root / "nodes.parquet"),
            )
            self.assertEqual(set(actual_edges.id), {"e1", "e2"})
            self.assertTrue(actual_edges.id.is_unique)
            self.assertEqual(set(actual_nodes.id), {"a", "b", "c"})
            self.assertEqual(
                set(
                    actual_edges.loc[actual_edges.id == "e1", "corridor_name"]
                    .iloc[0]
                    .split("/")
                ),
                {"Lobito Corridor", "Main corridor"},
            )

    def test_country_cache_preserves_both_sides_of_border_edges(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            edges = gpd.GeoDataFrame(
                {
                    "id": ["e1"],
                    "from_id": ["a"],
                    "to_id": ["b"],
                    "from_iso_a3": ["SDS"],
                    "to_iso_a3": ["SOL"],
                },
                geometry=[LineString([(30, 5), (31, 5)])],
                crs=4326,
            )
            nodes = gpd.GeoDataFrame(
                {"id": ["a", "b"], "iso_a3": ["SDS", "SOL"]},
                geometry=[Point(30, 5), Point(31, 5)],
                crs=4326,
            )
            edges.to_parquet(root / "raw_edges.parquet")
            nodes.to_parquet(root / "raw_nodes.parquet")
            convert(
                root / "raw_edges.parquet",
                root / "edges.parquet",
                ["from_iso_a3", "to_iso_a3"],
            )
            convert(root / "raw_nodes.parquet", root / "nodes.parquet", ["iso_a3"])
            result = CliRunner().invoke(
                partition_roads,
                [
                    "--edges",
                    str(root / "edges.parquet"),
                    "--nodes",
                    str(root / "nodes.parquet"),
                    "--output-directory",
                    str(root / "countries"),
                ],
            )
            self.assertEqual(result.exit_code, 0, (result.output, result.exception))
            for country in ("SSD", "SOM"):
                cached_edges = gpd.read_parquet(
                    root / "countries" / country / "edges.parquet"
                )
                cached_nodes = gpd.read_parquet(
                    root / "countries" / country / "nodes.parquet"
                )
                self.assertEqual(cached_edges.id.tolist(), ["e1"])
                self.assertEqual(set(cached_nodes.id), {"a", "b"})
                self.assertEqual(set(cached_nodes.iso_a3), {"SSD", "SOM"})
                self.assertEqual(cached_edges.crs.to_epsg(), 4326)

    def test_components_include_parallel_edges_and_isolated_nodes(self):
        nodes = gpd.GeoDataFrame(
            {"id": ["a", "b", "isolated"]},
            geometry=[Point(0, 0), Point(1, 0), Point(2, 0)],
            crs=4326,
        )
        edges = gpd.GeoDataFrame(
            {"id": ["e1", "e2"], "from_id": ["a", "a"], "to_id": ["b", "b"]},
            geometry=[LineString([(0, 0), (1, 0)])] * 2,
            crs=4326,
        )
        edges, nodes = components(edges, nodes)
        self.assertEqual(edges.component.tolist(), [0, 0])
        self.assertEqual(nodes.component.tolist(), [0, 0, 1])

    def test_missing_rail_endpoint_recovery_rejects_conflicting_geometry(self):
        edges = gpd.GeoDataFrame(
            {"source": [1, 2], "target": [2, 3]},
            geometry=[LineString([(0, 0), (1, 0)]), LineString([(1, 0), (2, 0)])],
            crs=4326,
        )
        nodes = gpd.GeoDataFrame(
            {"oid": [1, 3]}, geometry=[Point(0, 0), Point(2, 0)], crs=4326
        )
        repaired = restore_missing_endpoint_nodes(edges, nodes)
        self.assertEqual(set(repaired.oid), {1, 2, 3})
        self.assertEqual(repaired.loc[repaired.oid == 2].geometry.iloc[0], Point(1, 0))
        self.assertEqual(set(nodes.oid), {1, 3})
        edges.loc[1, "geometry"] = LineString([(5, 0), (2, 0)])
        with self.assertRaisesRegex(ValueError, "Conflicting edge endpoint"):
            restore_missing_endpoint_nodes(edges, nodes)

    def test_staging_preserves_archive_and_existing_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "archive" / "source.csv"
            source.parent.mkdir()
            source.write_text("id\n1\n")
            os.utime(source, (1_600_000_000, 1_600_000_000))
            before = source.stat()
            target = root / "preparation" / "source.csv"
            stage(source, target)
            stage(source, target)
            self.assertEqual(target.read_bytes(), source.read_bytes())
            self.assertEqual(source.stat().st_mtime_ns, before.st_mtime_ns)
            self.assertEqual(list(source.parent.iterdir()), [source])
            target.write_text("id\n2\n")
            with self.assertRaisesRegex(ValueError, "staged file differs"):
                stage(source, target)
            self.assertEqual(target.read_text(), "id\n2\n")

    def test_staging_rejects_active_sqlite_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.gpkg"
            source.write_bytes(b"incomplete database")
            os.utime(source, (1_600_000_000, 1_600_000_000))
            Path(str(source) + "-wal").write_bytes(b"pending transactions")
            target = root / "preparation" / "input.gpkg"
            with self.assertRaisesRegex(ValueError, "nonempty SQLite WAL"):
                stage(source, target)
            self.assertFalse(target.exists())

    def test_shared_nodes_connect_but_grade_separated_crossing_does_not(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            coordinates = {
                1: (28.0, -12.0),
                2: (28.1, -12.0),
                3: (28.2, -12.0),
                4: (28.1, -12.1),
                5: (28.1, -11.9),
                6: (28.1, -12.0),
                7: (28.3, -12.1),
            }
            nodes = "".join(
                f'<node id="{ref}" lon="{lon}" lat="{lat}" version="1"/>'
                for ref, (lon, lat) in coordinates.items()
            )
            ways = "".join(
                f'<way id="{ref}" version="1">'
                + "".join(f'<nd ref="{node}"/>' for node in refs)
                + '<tag k="highway" v="primary"/></way>'
                for ref, refs in [(10, [1, 2, 3]), (20, [4, 2, 5]), (30, [6, 7])]
            )
            osm = root / "roads.osm"
            osm.write_text(f'<osm version="0.6">{nodes}{ways}</osm>')
            countries = root / "countries.gpkg"
            gpd.GeoDataFrame(
                {"ADM0_A3": ["ZMB"]},
                geometry=[Polygon([(27, -13), (29, -13), (29, -11), (27, -11)])],
                crs=4326,
            ).to_file(countries)
            edges_path, nodes_path = root / "edges.parquet", root / "nodes.parquet"
            result = CliRunner().invoke(
                build_roads,
                [
                    "--pbf",
                    str(osm),
                    "--countries",
                    str(countries),
                    "--output-edges",
                    str(edges_path),
                    "--output-nodes",
                    str(nodes_path),
                ],
            )
            self.assertEqual(result.exit_code, 0, (result.output, result.exception))
            edges, nodes = gpd.read_parquet(edges_path), gpd.read_parquet(nodes_path)
            self.assertEqual((len(edges), len(nodes)), (5, 7))
            self.assertTrue(edges.id.is_unique and nodes.id.is_unique)
            self.assertEqual(set(edges.from_iso_a3), {"ZMB"})
            self.assertTrue((edges.length_m > 0).all())
            self.assertEqual(
                sum((edges.from_id == "road_n2") | (edges.to_id == "road_n2")), 4
            )
            self.assertEqual(
                sum((edges.from_id == "road_n6") | (edges.to_id == "road_n6")), 1
            )
            geometries = nodes.set_index("id").geometry
            for edge in edges.itertuples():
                self.assertEqual(
                    edge.geometry.coords[0], geometries[edge.from_id].coords[0]
                )
                self.assertEqual(
                    edge.geometry.coords[-1], geometries[edge.to_id].coords[0]
                )

            # The cached-reference, parallel path must produce the same graph
            # and attributes as standalone serial conversion.
            refs, info = root / "references.parquet", root / "reference_info.json"
            result = CliRunner().invoke(
                count_road_references,
                [
                    "--pbf",
                    str(osm),
                    "--output-references",
                    str(refs),
                    "--output-info",
                    str(info),
                ],
            )
            self.assertEqual(result.exit_code, 0, (result.output, result.exception))
            parallel_edges, parallel_nodes = (
                root / "parallel_edges.parquet",
                root / "parallel_nodes.parquet",
            )
            result = CliRunner().invoke(
                build_roads,
                [
                    "--pbf",
                    str(osm),
                    "--countries",
                    str(countries),
                    "--references",
                    str(refs),
                    "--processes",
                    "2",
                    "--output-edges",
                    str(parallel_edges),
                    "--output-nodes",
                    str(parallel_nodes),
                ],
            )
            self.assertEqual(result.exit_code, 0, (result.output, result.exception))
            pd.testing.assert_frame_equal(edges, gpd.read_parquet(parallel_edges))
            pd.testing.assert_frame_equal(nodes, gpd.read_parquet(parallel_nodes))


if __name__ == "__main__":
    unittest.main()
