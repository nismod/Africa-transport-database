"""Regression checks on built outputs, from the v3-vs-next review notebooks.

Each check is skipped when the output it reads has not been built. Run after a
rebuild: ``python -m unittest tests.test_build_regressions``.
"""

import unittest
from pathlib import Path

import geopandas as gpd
import networkx as nx
import pandas as pd

from aftdb.geo import geodesic_lengths
from aftdb.io import layer_path, read_layer

DATA = Path("data")
RESULTS = Path("results")
V3 = DATA / "zenodo/v3"
RAIL = DATA / "infrastructure/africa_railways_network.gpkg"


def require(*paths):
    missing = [str(p) for p in paths if not Path(p).exists()]
    if missing:
        raise unittest.SkipTest(f"not built: {', '.join(missing)}")


def edges(path, **kwargs):
    return gpd.read_file(path, layer="edges", ignore_geometry=True, **kwargs)


class RailRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require(RAIL, V3 / "africa_railways_network.gpkg")
        cls.rail = edges(RAIL)
        cls.v3 = edges(V3 / "africa_railways_network.gpkg")
        graph = nx.Graph()
        graph.add_edges_from(zip(cls.rail.from_id, cls.rail.to_id))
        cls.component = {
            node: i for i, nodes in enumerate(nx.connected_components(graph)) for node in nodes
        }
        cls.rail["component"] = cls.rail.from_id.map(cls.component)
        km = cls.rail.groupby("component").length_m.sum()
        cls.giant = km.idxmax()

    def test_no_line_is_stored_twice(self):
        ratio = (
            self.rail.groupby("line").length_m.sum()
            / self.v3.groupby("line").length_m.sum()
        ).dropna()
        self.assertFalse((ratio > 1.5).any(), ratio[ratio > 1.5].to_dict())

    def test_deleted_base_sgr_lines_are_absent(self):
        for line in ("SGR Phases 3 - 5",):
            self.assertFalse((self.rail.line == line).any(), line)

    def test_east_africa_lines_stay_in_the_giant_component(self):
        for line in (
            "East Africa Standard Gauge Railway",
            "Ethio-Djibouti Railway",
            "Great Lakes Line (Kisangani – Ubundu)",
        ):
            components = set(self.rail.loc[self.rail.line == line, "component"])
            self.assertEqual(components, {self.giant}, line)

    def test_project_lines_join_the_base_network(self):
        def components_of(line):
            return set(self.rail.loc[self.rail.line == line, "component"])

        self.assertLessEqual(
            components_of("Lomé – Cinkassé Railway"), components_of("Lomé to Blitta")
        )
        self.assertTrue(
            components_of("Conakry-Kankan Railway")
            & components_of("Conakry-Kindia (CBK) Km36-Kindia")
        )

    def test_authored_statuses(self):
        expected = {
            "Conakry-Kankan Railway": {"planned"},
            "Lomé to Blitta": {"proposed"},
        }
        for line, status in expected.items():
            self.assertEqual(set(self.rail.loc[self.rail.line == line, "status"]), status)

    def test_total_length_close_to_v3(self):
        # v3 lengths are World Mercator; compare with v3 geometry measured
        # geodesically, as length_m now is.
        v3 = gpd.read_file(V3 / "africa_railways_network.gpkg", layer="edges")
        change = self.rail.length_m.sum() / geodesic_lengths(v3.geometry).sum() - 1
        self.assertLess(abs(change), 0.01, f"{change:+.2%}")

    def test_lengths_are_geodesic(self):
        rail = gpd.read_file(RAIL, layer="edges").sample(500, random_state=0)
        difference = (rail.length_m - geodesic_lengths(rail.geometry)).abs()
        self.assertLess(difference.max(), 1.0)


class MaritimeRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        template = str(DATA / "maritime/maritime_africa_{layer}_portwatch.geoparquet")
        require(*(layer_path(template, layer) for layer in ("nodes", "edges")))
        cls.edges = pd.DataFrame(read_layer(template, "edges").drop(columns="geometry"))
        cls.nodes = pd.DataFrame(read_layer(template, "nodes").drop(columns="geometry"))

    def test_oil_terminals_are_maritime_only(self):
        terminals = set(self.nodes.id[self.nodes.infra == "oil terminal"])
        self.assertTrue(terminals)
        links = self.edges[self.edges.from_id.isin(terminals)]
        self.assertEqual(set(links.to_infra), {"maritime"})
        self.assertIn("Cap Lopez", set(self.nodes.name))

    def test_no_double_underscore_ids(self):
        for frame, columns in ((self.edges, ("from_id", "to_id")), (self.nodes, ("id",))):
            for column in columns:
                bad = frame[column].astype(str).str.contains("__")
                self.assertFalse(bad.any(), frame.loc[bad, column].head().tolist())


PACKAGE = DATA / "zenodo/next"


class PackageRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require(PACKAGE / "africa_roads_network.gpkg", PACKAGE / "africa_multimodal.gpkg")

    def test_tertiary_roads_and_access_paths(self):
        roads = edges(PACKAGE / "africa_roads_network.gpkg",
                      columns=["tag_highway", "access_for", "replacement_median_usd"])
        self.assertIn("tertiary", set(roads.tag_highway))
        self.assertTrue(roads.access_for.notna().any())
        self.assertFalse(roads.replacement_median_usd.isna().any())

    def test_airports_are_anchored_and_linked_to_roads(self):
        airports = gpd.read_file(PACKAGE / "africa_airport_network.gpkg", layer="nodes",
                                 ignore_geometry=True)
        self.assertGreater((airports.anchor_source == "terminal").mean(), 0.3)
        links = edges(PACKAGE / "africa_multimodal.gpkg")
        linked = set(links.from_id) | set(links.to_id)
        share = airports.id.isin(linked).mean()
        self.assertGreater(share, 0.95, f"{share:.1%} of airports linked")

    def test_islands_are_in_scope(self):
        nodes = gpd.read_file(PACKAGE / "africa_roads_network.gpkg", layer="nodes",
                              ignore_geometry=True, columns=["iso3"])
        self.assertTrue({"REU", "MYT", "SHN", "ESP", "PRT"} <= set(nodes.iso3))
        airports = gpd.read_file(PACKAGE / "africa_airport_network.gpkg", layer="nodes",
                                 ignore_geometry=True)
        self.assertTrue({"airport_LPA", "airport_FNC", "airport_RUN", "airport_HLE"}
                        <= set(airports.id))
        ports = gpd.read_file(PACKAGE / "africa_maritime_network.gpkg", layer="nodes",
                              ignore_geometry=True)
        island_ports = set(ports[ports.infra == "port"].iso3)
        self.assertTrue({"ESP", "PRT", "REU", "MYT"} <= island_ports)

    def test_cost_tables(self):
        corridors = pd.read_csv(PACKAGE / "africa_corridors_costs.csv")
        rails = pd.read_csv(PACKAGE / "africa_rails_costs.csv")
        self.assertTrue((corridors.upgrade_median_usd <= corridors.replacement_median_usd).all())
        self.assertTrue((rails.investment_median_usd <= rails.replacement_median_usd).all())
        self.assertEqual(set(rails.price_year), {2025})


if __name__ == "__main__":
    unittest.main()
