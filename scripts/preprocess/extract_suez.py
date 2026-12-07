# Code to extract the suez canal navigation route
import re

import click
import geopandas as gpd
import pandas as pd
from tqdm import tqdm

from aftdb.utils import components, create_network_from_nodes_and_edges

tqdm.pandas()

SUEZ_NAMES = {"قناة السويس", "قناة السويس الجديدة", "Suez Canal", "New Suez Canal"}


@click.command()
@click.option("--waterways", required=True, type=click.Path(exists=True))
@click.option("--global-ports", required=True, type=click.Path(exists=True))
@click.option("--output-network", required=True, type=click.Path())
def main(waterways, global_ports, output_network):
    """Turn the Suez Canal OpenStreetMap waterways into a topological network"""
    # Canal ways named as the Suez Canal or the New Suez Canal. The explicit
    # names leave out the separately named freshwater (Ismailia) canal.
    waterways_df = gpd.read_parquet(waterways)
    names = waterways_df["name"].isin(SUEZ_NAMES) | waterways_df["name_en"].isin(SUEZ_NAMES)
    suez_canal = waterways_df[(waterways_df["waterway"] == "canal") & names]
    if suez_canal.empty:
        raise click.ClickException("No OSM canal ways named as the Suez Canal")
    # Convert to a topological network
    network = create_network_from_nodes_and_edges(None, suez_canal, "water")
    edges, nodes = components(
        network.edges, network.nodes, "node_id", "edge_id", "from_node", "to_node"
    )

    # Rename nodes to match global nodes layer
    df_global_ports = gpd.read_file(global_ports)

    nodes["infra"] = "maritime"
    prt = df_global_ports[df_global_ports["infra"] == "maritime"]
    max_port_id = max(
        [int(re.findall(r"\d+", v)[0]) for v in prt["id"].values.tolist()]
    )
    nodes["id"] = list(max_port_id + 1 + nodes.index.values)
    # Source form without the underscore, like the global maritime nodes;
    # ports_new_merge normalises both with ids.underscore_ids.
    nodes["id"] = "maritime" + nodes.id.astype(str)
    edges = pd.merge(
        edges,
        nodes[["node_id", "id"]],
        how="left",
        left_on=["from_node"],
        right_on=["node_id"],
    )
    edges.drop("node_id", axis=1, inplace=True)
    edges.rename(columns={"id": "from_id"}, inplace=True)
    edges = pd.merge(
        edges,
        nodes[["node_id", "id"]],
        how="left",
        left_on=["to_node"],
        right_on=["node_id"],
    )
    edges.rename(columns={"id": "to_id"}, inplace=True)
    edges.drop("node_id", axis=1, inplace=True)
    edges["from_infra"] = "maritime"
    edges["to_infra"] = "maritime"
    # Write the Suez Canal routes to a GPKG
    gpd.GeoDataFrame(edges, geometry="geometry", crs=waterways_df.crs).to_file(
        output_network, layer="edges", driver="GPKG"
    )
    gpd.GeoDataFrame(nodes, geometry="geometry", crs=waterways_df.crs).to_file(
        output_network, layer="nodes", driver="GPKG"
    )


if __name__ == "__main__":
    main()
