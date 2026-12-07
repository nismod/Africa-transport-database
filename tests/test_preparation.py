"""Checks for archive preservation, preparation steps and manual edits."""

import json
import os
import tempfile
import unittest
from pathlib import Path

import geopandas as gpd
import pandas as pd
from click.testing import CliRunner
from shapely.geometry import LineString, Point, box

from aftdb.utils import components, create_network_from_nodes_and_edges
from scripts.preprocess.airport_network import main as build_airports
from scripts.preprocess.apply_manual_edits import apply_patches
from scripts.preprocess.rail_data_cleaning import restore_missing_endpoint_nodes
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



if __name__ == "__main__":
    unittest.main()
