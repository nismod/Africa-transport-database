import click
import geopandas as gpd
import igraph as ig
import numpy as np
import pandas as pd
from tqdm import tqdm

from aftdb.boundaries import add_iso_code
from aftdb.geo import geodesic_lengths
from aftdb.iww import get_components_and_size
from aftdb.utils import network_od_path_estimations

tqdm.pandas()


@click.command()
@click.option(
    "--network-edges",
    "output_network_edges",
    required=True,
    type=click.Path(exists=True),
)
@click.option(
    "--network-nodes",
    "output_network_nodes",
    required=True,
    type=click.Path(exists=True),
)
@click.option("--africa-adm0", required=True, type=click.Path(exists=True))
@click.option("--output-network", required=True, type=click.Path())
def main(output_network_edges, output_network_nodes, africa_adm0, output_network):
    """Select the river and lake routes connecting the prepared ports."""
    epsg_meters = 3395
    # Step 3: Get the specific routes that connect IWW ports in Congo basin, reject other routes
    edges = gpd.read_parquet(output_network_edges)
    nodes = gpd.read_parquet(output_network_nodes)

    edges = edges.to_crs(epsg=epsg_meters)
    nodes = nodes.to_crs(epsg=epsg_meters)
    routing_edges = edges[["from_node", "to_node", "edge_id", "geometry"]]
    routing_edges["distance"] = routing_edges.geometry.length
    G = ig.Graph.TupleList(
        routing_edges.itertuples(index=False),
        edge_attrs=list(routing_edges.columns)[2:],
    )  # could just go?

    all_edges = []
    ports = nodes[~nodes["infra"].isna()]["node_id"].values.tolist()
    for o in range(len(ports) - 1):
        origin = ports[o]
        destinations = ports[o + 1 :]
        e, _c = network_od_path_estimations(
            G, origin, destinations, "distance", "edge_id"
        )
        all_edges += e

    all_edges = list({item for sublist in all_edges for item in sublist})
    africa_edges = edges[edges["edge_id"].isin(all_edges)]

    all_nodes = list(
        set(
            africa_edges["from_node"].values.tolist()
            + africa_edges["to_node"].values.tolist()
        )
    )
    africa_nodes = nodes[nodes["node_id"].isin(all_nodes)]

    africa_nodes["infra"] = np.where(
        africa_nodes["infra"].isna(), "IWW route", africa_nodes["infra"]
    )
    # Adding missing iso3 codes

    missing_isos = africa_nodes[africa_nodes["iso3"].isna()]
    missing_isos = add_iso_code(missing_isos, africa_adm0)
    for del_col in ["index", "index_right", "lat", "lon"]:
        if del_col in missing_isos.columns.values.tolist():
            missing_isos.drop(del_col, axis=1, inplace=True)
    iso_nodes = africa_nodes[~africa_nodes["iso3"].isna()]

    # Clean and create final Africa nodes and edges

    africa_nodes = pd.concat([iso_nodes, missing_isos], axis=0, ignore_index=True)

    africa_edges = pd.merge(
        africa_edges,
        africa_nodes[["node_id", "iso3", "infra"]],
        how="left",
        left_on=["from_node"],
        right_on=["node_id"],
    )
    africa_edges.rename(
        columns={"iso3": "from_iso_a3", "infra": "from_infra"}, inplace=True
    )
    africa_edges.drop("node_id", axis=1, inplace=True)
    africa_edges = pd.merge(
        africa_edges,
        africa_nodes[["node_id", "iso3", "infra"]],
        how="left",
        left_on=["to_node"],
        right_on=["node_id"],
    )
    africa_edges.rename(
        columns={"iso3": "to_iso_a3", "infra": "to_infra"}, inplace=True
    )
    africa_edges.drop("node_id", axis=1, inplace=True)
    africa_edges["length_m"] = geodesic_lengths(africa_edges.geometry)
    africa_edges, africa_nodes = get_components_and_size(
        africa_edges, africa_nodes, network_crs=epsg_meters
    )
    africa_edges.rename(
        columns={"edge_id": "id", "from_node": "from_id", "to_node": "to_id"},
        inplace=True,
    )
    africa_nodes.rename(columns={"node_id": "id"}, inplace=True)

    # Save nodes and edges

    africa_edges = africa_edges.to_crs(epsg=4326)
    africa_nodes = africa_nodes.to_crs(epsg=4326)
    africa_nodes[
        [
            "id",
            "name",
            "country",
            "iso3",
            "infra",
            "waterbody",
            "component",
            "geometry",
        ]
    ].to_file(
        output_network,
        layer="nodes",
        driver="GPKG",
    )
    africa_edges[
        [
            "id",
            "from_id",
            "to_id",
            "from_infra",
            "to_infra",
            "from_iso_a3",
            "to_iso_a3",
            "component",
            "length_m",
            "geometry",
        ]
    ].to_file(
        output_network,
        layer="edges",
        driver="GPKG",
    )


if __name__ == "__main__":
    main()
