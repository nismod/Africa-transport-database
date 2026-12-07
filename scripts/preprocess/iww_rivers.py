"""Build the river and navigable-canal topology as a workflow intermediate.

Rivers are every OSM ``waterway=river`` way. Canals count only when tagged
navigable (``boat``, ``motorboat`` or ``ship`` = yes/designated, or a ``CEMT``
class): most African canals are irrigation canals. Excluded canal length is
written to a report.
"""

import json

import click
import geopandas as gpd

from aftdb.iww import network_creation
from aftdb.utils import geodesic_lengths

NAVIGABLE = {"yes", "designated"}


def navigable(frame):
    tagged = frame[["boat", "motorboat", "ship"]].isin(NAVIGABLE).any(axis=1)
    return tagged | frame["CEMT"].notna()


@click.command()
@click.option("--waterways", required=True, type=click.Path(exists=True))
@click.option("--output-river-edges", required=True, type=click.Path())
@click.option("--output-river-nodes", required=True, type=click.Path())
@click.option("--output-report", required=True, type=click.Path())
def main(waterways, output_river_edges, output_river_nodes, output_report):
    ways = gpd.read_parquet(waterways)
    canals = ways.waterway == "canal"
    keep = (ways.waterway == "river") | (canals & navigable(ways))
    excluded = ways[canals & ~keep]
    report = {
        "river_km": round(geodesic_lengths(ways[ways.waterway == "river"].geometry).sum() / 1e3),
        "navigable_canal_km": round(geodesic_lengths(ways[canals & keep].geometry).sum() / 1e3),
        "excluded_canal_km": round(geodesic_lengths(excluded.geometry).sum() / 1e3),
        "excluded_canal_ways": int(len(excluded)),
    }
    with open(output_report, "w", encoding="utf8") as stream:
        json.dump(report, stream, indent=2)
    print(report)
    network_creation(None, ways[keep], output_river_edges, output_river_nodes)


if __name__ == "__main__":
    main()
