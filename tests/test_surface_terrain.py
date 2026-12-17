"""Tests for the Planet surface fill (aftdb.surface), terrain metrics
(aftdb.terrain), the scope-part relabel and graph reweighting."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
from shapely.geometry import LineString, Point

from aftdb.roadgraph import RoadGraph
from aftdb.surface import add_surface
from aftdb.terrain import (
    CELL,
    TILE,
    along_road_grade,
    cells,
    group_range,
    horn_slope,
    padded_tile,
    slope_degrees,
    tile_name,
    weighted_stats,
)


def load_script(name):
    path = Path(__file__).parents[1] / "scripts" / "preprocess" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SurfaceTests(unittest.TestCase):
    def test_planet_fills_only_missing_tags(self):
        edges = pd.DataFrame({
            "osm_way_id": [1, 2, 3, 4, 5],
            "tag_surface": ["asphalt", None, None, None, ""],
            "paved": [True, False, True, False, False],
            "material": ["asphalt", "gravel", "asphalt", "gravel", "gravel"],
            "bridge": [False, False, False, True, False],
        })
        planet = pd.DataFrame({
            "osm_way_id": [1, 2, 3, 4],
            "planet_surface_2024": ["unpaved", "paved", "unpaved", "paved"],
            "planet_surface_2020": ["unpaved", "unpaved", "unknown", "paved"],
            "planet_width_class": pd.array([3, 2, None, 1], dtype="Int64"),
        })
        result = add_surface(edges, planet)
        self.assertEqual(result.paved.tolist(), [True, True, False, True, False])
        self.assertEqual(result.material.tolist(), ["asphalt", "asphalt", "gravel", "asphalt", "gravel"])
        self.assertEqual(result.asset_type.tolist(),
                         ["road_paved", "road_paved", "road_unpaved", "road_bridge", "road_unpaved"])
        self.assertEqual(result.surface_source.tolist(),
                         ["OSM surface tag", "Planet 2024", "Planet 2024", "Planet 2024", "class default"])
        self.assertEqual(result.planet_surface_2020.tolist()[:2], ["unpaved", "unpaved"])


class TerrainTests(unittest.TestCase):
    def test_weighted_stats(self):
        group = np.array([0, 0, 0, 1, 1, 2])
        weight = np.array([1.0, 1.0, 8.0, 1.0, 1.0, 1.0])
        value = np.array([1.0, 5.0, 2.0, 3.0, np.nan, 7.0])
        mean, p95, maximum = weighted_stats(group, weight, value, 4)
        np.testing.assert_allclose(mean[:3], [2.2, 3.0, 7.0])
        np.testing.assert_allclose(p95[:3], [5.0, 3.0, 7.0])
        np.testing.assert_allclose(maximum[:3], [5.0, 3.0, 7.0])
        self.assertTrue(np.isnan(mean[3]) and np.isnan(p95[3]))
        np.testing.assert_allclose(group_range(group, value, 4)[:3], [4.0, 0.0, 0.0])
        self.assertTrue(np.isnan(weighted_stats(group, weight, value * np.nan, 4)[0]).all())

    def test_slope_of_a_plane(self):
        # 1 m per cell eastwards at the equator: atan(1 / 30.9 m).
        elevation = np.tile(np.arange(10, dtype=np.float32), (10, 1))
        self.assertAlmostEqual(float(slope_degrees(elevation, 0.0)[5, 5]), 1.852, places=2)

    def test_slope_tiles_use_neighbour_borders(self):
        # A plane rising 1 m per cell eastwards over two small adjacent tiles
        # (lon 0 and 1, lat 0): the slope at the shared edge equals the
        # interior slope; the outer edge (no neighbour) is one-sided.
        import rasterio
        from rasterio.transform import from_origin

        size = 8
        available = set()
        with tempfile.TemporaryDirectory() as tmp:
            for lon in (0, 1):
                name = tile_name(lon + 180, 89)
                available.add(name)
                values = np.tile(np.arange(size, dtype=np.float32) + lon * size, (size, 1))
                transform = from_origin(lon - CELL / 2, 1 + CELL / 2, 1 / size, 1 / size)
                with rasterio.open(Path(tmp) / f"{name}.tif", "w", driver="GTiff", width=size,
                                   height=size, count=1, dtype="float32", crs="EPSG:4326",
                                   transform=transform) as out:
                    out.write(values, 1)
            z, _ = padded_tile(tmp, available, 180, 89)
            self.assertEqual(z.shape, (size + 2, size + 2))
            np.testing.assert_allclose(z[1:-1, -1], size)  # first column of the east tile
            np.testing.assert_allclose(z[1:-1, 0], 0)  # no west tile: edge repeated
            slope = horn_slope(z, 0.0)
            self.assertAlmostEqual(float(slope[4, -1]), float(slope[4, 4]), places=5)
            self.assertLess(float(slope[4, 0]), float(slope[4, 4]))
            script = load_script("glo30_slope")
            self.assertEqual(script.tile_position(tile_name(180 + 1, 89)), (181, 89))
            self.assertEqual(script.neighbours(tile_name(180, 89), available), [tile_name(181, 89)])

    def test_along_road_grade(self):
        # Edge 0: 300 m rising 10 m per 100 m. Edge 1: 300 m flat with a 30 m
        # bump on its middle piece. Edge 2: under 50 m. Edge 3: no start.
        edge = np.array([0, 0, 0, 1, 1, 1, 2, 3, 3])
        length = np.array([100.0, 100, 100, 100, 100, 100, 40, 100, 100])
        elevation = np.array([5.0, 15, 25, 0, 30, 0, 1, 1, 1])
        start = np.array([0.0, 0, 0, np.nan])
        end = np.array([30.0, 0, 1, 1])
        p95, maximum = along_road_grade(edge, length, elevation, start, end, 4)
        np.testing.assert_allclose(p95[0], 10.0)
        np.testing.assert_allclose(maximum[0], 10.0)
        # The bump rises 30 m over 100 m (midpoint 50 m to 150 m): a 150 m
        # window starting at 0 sees 0 -> 15 m (interpolated): 10%.
        self.assertGreater(maximum[1], 10.0)
        self.assertLessEqual(maximum[1], 30.0)
        self.assertTrue(np.isnan(p95[2]) and np.isnan(maximum[3]))

    def test_batch_metrics_on_a_tilted_plane(self):
        # Elevation rises 1 m per cell eastwards; slope 2 degrees everywhere.
        class Plane:
            def sample(self, column, row):
                column = np.asarray(column, dtype=np.float64)
                return (column - 648_000).astype(np.float32), np.full(len(column), 2.0, np.float32)

        script = load_script("road_terrain")
        line = LineString([(0.0002, 0.0001), (0.0102, 0.0001)])  # about 1.1 km east
        length = np.array([script.segment_lengths(np.array([line]))[0]])
        out = script.batch_metrics(np.array([line]), length, Plane())
        per_cell = 1 / (CELL * 111_320)  # m rise per m east
        self.assertAlmostEqual(float(out["terrain_grade_max_pct"][0]), 100 * per_cell, delta=0.3)
        self.assertAlmostEqual(float(out["terrain_grade_p95_pct"][0]), 100 * per_cell, delta=0.3)
        self.assertAlmostEqual(float(out["terrain_gradient_pct"][0]), 100 * per_cell, delta=0.3)
        # Running east, the ground is level at right angles to the road.
        for side in ("left", "right"):
            self.assertAlmostEqual(float(out[f"terrain_roadside_{side}_p95_deg"][0]), 0.0, places=3)

        # Running north, the ground falls to the left (west) and rises to the
        # right (east) at the plane's slope; running south, the other way.
        plane = np.degrees(np.arctan(per_cell))
        for line, left in ((LineString([(0.0002, 0.0001), (0.0002, 0.0101)]), -plane),
                           (LineString([(0.0002, 0.0101), (0.0002, 0.0001)]), plane)):
            length = np.array([script.segment_lengths(np.array([line]))[0]])
            out = script.batch_metrics(np.array([line]), length, Plane())
            for side, value in (("left", left), ("right", -left)):
                for stat in ("mean", "p05", "p95"):
                    self.assertAlmostEqual(
                        float(out[f"terrain_roadside_{side}_{stat}_deg"][0]), value, delta=0.01)

    def test_tiles_follow_glo30_naming(self):
        column, row = cells([29.0, 29.9998, -0.5], [-1.0, -1.9998, 0.5])
        names = [tile_name(c // TILE, r // TILE) for c, r in zip(column, row)]
        self.assertEqual(names[:2], ["Copernicus_DSM_COG_10_S02_00_E029_00_DEM"] * 2)
        self.assertEqual(names[2], "Copernicus_DSM_COG_10_N00_00_W001_00_DEM")


class RelabelTests(unittest.TestCase):
    def test_scope_part_nodes_take_the_part_code(self):
        module = load_script("road_topology_countries")
        scope = {"include_parts": [
            {"name": "Réunion", "source_iso3": "FRA", "iso3": "REU", "bbox": [55.1, -21.5, 56.0, -20.8]},
            {"name": "Canaries", "source_iso3": "ESP", "iso3": "ESP", "bbox": [-18.5, 27.4, -13.2, 29.6]},
        ]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scope.json"
            path.write_text(json.dumps(scope))
            points = shapely.points([(55.5, -21.0), (2.0, 46.0), (55.5, -21.0)])
            iso3 = np.array(["FRA", "FRA", "REU"], dtype=object)
            result = module.relabel_scope_parts(points, iso3, path)
        self.assertEqual(result.tolist(), ["REU", "FRA", "REU"])


class GraphTests(unittest.TestCase):
    def test_reweighted_routes_by_the_new_weights(self):
        # Two routes 0-1-3 (cheap by cost) and 0-2-3 (short by length).
        graph = RoadGraph(np.array([0, 1, 0, 2]), np.array([1, 3, 2, 3]),
                          np.array([1.0, 1.0, 5.0, 5.0]), np.arange(4))
        self.assertEqual(sorted(graph.route(0, [3])[0]), [0, 1])
        lengths = np.array([10.0, 10.0, 2.0, 2.0])
        self.assertEqual(sorted(graph.reweighted(lengths).route(0, [3])[0]), [2, 3])
        self.assertEqual(sorted(graph.route(0, [3])[0]), [0, 1])


if __name__ == "__main__":
    unittest.main()
