"""Build the river topology as a reusable workflow intermediate."""

import click
import geopandas as gpd

from aftdb.iww import network_creation


@click.command()
@click.option("--waterways", required=True, type=click.Path(exists=True))
@click.option("--output-river-edges", required=True, type=click.Path())
@click.option("--output-river-nodes", required=True, type=click.Path())
def main(waterways, output_river_edges, output_river_nodes):
    # Step 1: Take the OSM rivers data and convert it into a network
    edges = gpd.read_parquet(waterways)

    edges = edges[
        edges["waterway"] == "river"
    ]  # Only select the rivers because they will be used for navigation
    network_creation(None, edges, output_river_edges, output_river_nodes)


if __name__ == "__main__":
    main()
