"""Attach the prepared port locations and known routes to the river network."""

import click
import geopandas as gpd
import pandas as pd
from shapely.geometry import LineString
from tqdm import tqdm

from aftdb.iww import network_creation

tqdm.pandas()


@click.command()
@click.option(
    "--river-edges", "output_river_edges", required=True, type=click.Path(exists=True)
)
@click.option("--iww-ports", required=True, type=click.Path(exists=True))
@click.option("--output-network-edges", required=True, type=click.Path())
@click.option("--output-network-nodes", required=True, type=click.Path())
def main(output_river_edges, iww_ports, output_network_edges, output_network_nodes):
    # World Mercator here is only a conformal plane for snkit's nearest-point
    # linking of ports to rivers (no distance threshold is involved). In plain
    # lon/lat the link feet move by up to 85 m and most links get longer.
    epsg_meters = 3395
    # Step 2: Select the big connected rivers across Africa based on the largest component sizes
    component_size_threshold = (
        750  # We checked this from the result of the previous step
    )
    edges = gpd.read_parquet(output_river_edges)
    edges = edges[edges["component_size"] > component_size_threshold]
    edges.drop(
        ["edge_id", "from_node", "to_node", "component", "component_size"],
        axis=1,
        inplace=True,
    )

    # IWW_ports: IWW ports data from different datasets were taken and combined,
    # then we produced a final version of the selected ports and routes between them by manual cleaning
    # IWW ports
    df_ports = pd.read_excel(
        iww_ports,
        sheet_name="selected_ports",
    )
    df_ports["geometry"] = gpd.points_from_xy(df_ports["lon"], df_ports["lat"])
    df_ports["infra"] = df_ports.progress_apply(lambda x: f"IWW {x.infra}", axis=1)
    df_ports = gpd.GeoDataFrame(df_ports, geometry="geometry", crs="EPSG:4326")

    # known lake routes connecting ports - merge ports and routing files

    df_lake_routes = pd.read_excel(
        iww_ports,
        sheet_name="known_connections",
    )

    df_lake_routes = pd.merge(
        df_lake_routes,
        df_ports[["name", "geometry"]],
        how="left",
        left_on=["from_port"],
        right_on=["name"],
    )
    df_lake_routes.drop("name", axis=1, inplace=True)
    df_lake_routes.rename(columns={"geometry": "from_geometry"}, inplace=True)
    df_lake_routes = pd.merge(
        df_lake_routes,
        df_ports[["name", "geometry"]],
        how="left",
        left_on=["to_port"],
        right_on=["name"],
    )
    df_lake_routes.drop("name", axis=1, inplace=True)
    df_lake_routes.rename(columns={"geometry": "to_geometry"}, inplace=True)
    df_lake_routes["geometry"] = df_lake_routes.progress_apply(
        lambda x: LineString([x.from_geometry, x.to_geometry]), axis=1
    )
    df_lake_routes.drop(["from_geometry", "to_geometry"], axis=1, inplace=True)

    df_routes = gpd.GeoDataFrame(
        pd.concat(
            [df_lake_routes[["geometry"]], edges[["geometry"]]],
            axis=0,
            ignore_index=True,
        ),
        geometry="geometry",
        crs="EPSG:4326",
    )

    network_creation(
        df_ports.to_crs(epsg=epsg_meters),
        df_routes.to_crs(epsg=epsg_meters),
        output_network_edges,
        output_network_nodes,
        snap_distance=6000,
        network_crs=epsg_meters,
    )


if __name__ == "__main__":
    main()
