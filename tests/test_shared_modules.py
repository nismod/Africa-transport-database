"""Tests for the shared aftdb.geo, aftdb.boundaries and aftdb.ids helpers."""

import unittest

import geopandas as gpd
import pandas as pd
from shapely.geometry import LineString, Point, Polygon, box

from aftdb.boundaries import BoundaryIndex, add_iso_code, assign_iso3
from aftdb.geo import (
    geodesic_distance,
    geodesic_lengths,
    local_metric_crs,
    nearest_join,
    nearest_within,
    sjoin_nearest_geodesic,
)
from aftdb.ids import PORT, prefixed, underscore_ids
from aftdb.io import layer_path, read_layer, write_layer


def boundaries():
    return gpd.GeoDataFrame(
        {"iso3": ["AAA", "BBB"], "country": ["Aland", "Bland"]},
        geometry=[box(0, 0, 10, 10), box(20, 0, 30, 10)],
        crs=4326,
    )


class GeoTests(unittest.TestCase):
    def test_one_degree_of_longitude_at_the_equator(self):
        length = geodesic_lengths(gpd.GeoSeries([LineString([(0, 0), (1, 0)])], crs=4326))
        self.assertAlmostEqual(length[0], 111_319.5, delta=1)
        self.assertAlmostEqual(geodesic_distance(Point(0, 0), Point(1, 0)), 111_319.5, delta=1)

    def test_projected_input_is_measured_geodesically(self):
        line = gpd.GeoSeries([LineString([(0, 0), (1, 0)])], crs=4326).to_crs(3857)
        self.assertAlmostEqual(geodesic_lengths(line)[0], 111_319.5, delta=1)

    def test_nearest_within_respects_the_limit(self):
        points = gpd.GeoSeries([Point(0, 0), Point(5, 5)], crs=4326)
        targets = gpd.GeoDataFrame(
            {"id": ["near", "far"]}, geometry=[Point(0, 0.001), Point(9, 9)], crs=4326
        )
        result = nearest_within(points, targets, max_m=1000)
        self.assertEqual(result.target.tolist()[0], "near")
        self.assertTrue(pd.isna(result.target.tolist()[1]))

    def test_nearest_is_geodesic_not_planar_degrees(self):
        # At 60N a degree of longitude is half a degree of latitude: the east
        # target is geodesically nearer although planar-farther in degrees.
        points = gpd.GeoDataFrame({"pid": [1]}, geometry=[Point(0, 60)], crs=4326)
        targets = gpd.GeoDataFrame(
            {"tid": ["north", "east"]}, geometry=[Point(0, 60.8), Point(1.2, 60)], crs=4326
        )
        joined = nearest_join(points, targets)
        self.assertEqual(list(joined.columns), ["pid", "geometry", "tid", "dist"])
        self.assertEqual(joined.tid[0], "east")
        self.assertAlmostEqual(joined.dist[0], geodesic_distance(Point(0, 60), Point(1.2, 60)))

    def test_sjoin_nearest_geodesic_matches_geopandas_columns(self):
        left = gpd.GeoDataFrame({"id": [1, 2], "a": [0, 0]},
                                geometry=[Point(0, 0), Point(5, 5)], crs=4326)
        right = gpd.GeoDataFrame({"id": [9], "b": ["x"]}, geometry=[Point(0, 0.01)], crs=4326)
        joined = sjoin_nearest_geodesic(left, right, 3000)
        self.assertEqual(list(joined.columns), ["id_left", "a", "geometry", "index_right", "id_right", "b"])
        self.assertEqual(joined.id_right.tolist()[0], 9)
        self.assertTrue(pd.isna(joined.index_right.tolist()[1]))

    def test_local_metric_crs_buffers_in_metres(self):
        line = gpd.GeoSeries([LineString([(30, -5), (30.01, -5)])], crs=4326)
        local = line.to_crs(local_metric_crs(line))
        self.assertAlmostEqual(local.length[0], geodesic_lengths(line)[0], delta=1)


class BoundaryTests(unittest.TestCase):
    def test_contained_and_offshore_points(self):
        points = gpd.GeoSeries(
            [Point(5, 5), Point(25, 5), Point(18, 5), Point(11, 5)], crs=4326
        )
        result = assign_iso3(points, boundaries())
        self.assertEqual(result.iso3.tolist(), ["AAA", "BBB", "BBB", "AAA"])
        self.assertEqual(result.contained.tolist(), [True, True, False, False])
        self.assertEqual(result.country.tolist()[0], "Aland")

    def test_nearest_uses_full_resolution_boundaries(self):
        # AAA's coast has a 0.008-degree bump, which the simplified copy
        # loses. The point is 0.012 degrees from the bump and 0.015 from BBB.
        coast = Polygon([(0, 0), (10, 0), (10, 4.99), (10.008, 4.99), (10.008, 5.01),
                         (10, 5.01), (10, 10), (0, 10)])
        frame = gpd.GeoDataFrame(
            {"iso3": ["AAA", "BBB"], "country": ["Aland", "Bland"]},
            geometry=[coast, box(10.035, 4, 11, 6)],
            crs=4326,
        )
        result = assign_iso3(gpd.GeoSeries([Point(10.02, 5)], crs=4326), frame)
        self.assertEqual(result.iso3.tolist(), ["AAA"])

    def test_lines_use_a_point_on_the_line(self):
        lines = gpd.GeoSeries([LineString([(21, 1), (29, 1)])], crs=4326)
        self.assertEqual(assign_iso3(lines, BoundaryIndex(boundaries())).iso3.tolist(), ["BBB"])

    def test_add_iso_code_replaces_existing_codes(self):
        frame = gpd.GeoDataFrame({"iso3": ["XXX"]}, geometry=[Point(5, 5)], crs=4326)
        result = add_iso_code(frame, boundaries())
        self.assertEqual(result.iso3.tolist(), ["AAA"])
        self.assertEqual(frame.iso3.tolist(), ["XXX"])


class IdTests(unittest.TestCase):
    def test_prefixes(self):
        self.assertEqual(list(prefixed(PORT, [1, 2])), ["port_1", "port_2"])
        self.assertEqual(
            underscore_ids(pd.Series(["port12", "port_3", "maritime4", "fso1"])).tolist(),
            ["port_12", "port_3", "maritime_4", "fso1"],
        )



class IoTests(unittest.TestCase):
    def test_template_and_geopackage_round_trip(self):
        import tempfile

        frame = gpd.GeoDataFrame(
            {"id": ["a", "b"]}, geometry=[Point(0, 0), Point(1, 1)], crs=4326
        ).set_index(pd.Index([5, 7]))
        with tempfile.TemporaryDirectory() as directory:
            template = f"{directory}/stage/net_{{layer}}_built.geoparquet"
            write_layer(frame, template, "nodes")
            self.assertTrue(layer_path(template, "nodes").endswith("net_nodes_built.geoparquet"))
            parquet = read_layer(template, "nodes")
            write_layer(frame, f"{directory}/net.gpkg", "nodes")
            gpkg = read_layer(f"{directory}/net.gpkg", "nodes")
        # Both forms drop the index, like a GeoPackage layer.
        self.assertEqual(list(parquet.index), [0, 1])
        self.assertEqual(parquet.id.tolist(), gpkg.id.tolist())
        self.assertTrue(parquet.geometry.geom_equals(gpkg.geometry).all())


if __name__ == "__main__":
    unittest.main()
