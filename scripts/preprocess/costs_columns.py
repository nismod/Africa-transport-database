import click
import geopandas as gpd
import pandas as pd
from tqdm import tqdm

tqdm.pandas()


@click.command()
@click.option("--nodes", required=True, type=click.Path(exists=True))
@click.option("--edges", required=True, type=click.Path(exists=True))
@click.option("--output-network", required=True, type=click.Path())
@click.option("--output-nodes", required=True, type=click.Path())
@click.option("--output-edges", required=True, type=click.Path())
def main(nodes, edges, output_network, output_nodes, output_edges):
    """Tidy the road node and edge columns and cap the lane count

    Write separate cleaned geoparquets so downstream steps can depend on them.
    """
    roads_nodes = gpd.read_parquet(nodes)
    roads_edges = gpd.read_parquet(edges)

    roads_nodes = roads_nodes.rename(columns={"iso_a3": "iso3"})

    roads_edges = roads_edges.sort_values(by="id").reset_index(drop=True)
    # Match the published nullable numeric tag fields; text values such as
    # "signals" or multiple lane values remain available in the raw topology.
    roads_edges["tag_maxspeed"] = pd.to_numeric(
        roads_edges["tag_maxspeed"], errors="coerce"
    )
    tag_lanes = pd.to_numeric(roads_edges["tag_lanes"], errors="coerce")
    roads_edges["tag_lanes"] = tag_lanes.where(tag_lanes.mod(1).eq(0))
    mask = roads_edges["lanes"] > 8

    for i in roads_edges.index[mask]:  # Iterate over indices where "lanes" > 8
        if i > 0:  # Ensure it's not the first row
            roads_edges.at[i, "lanes"] = roads_edges.at[i - 1, "lanes"]

    print(roads_edges)
    print("Max lanes:", max(roads_edges["lanes"]))

    roads_edges = roads_edges.rename(
        columns={"from_iso_a3": "from_iso3", "to_iso_a3": "to_iso3"}
    )
    roads_edges = roads_edges[
        [
            "id",
            "from_id",
            "to_id",
            "from_iso3",
            "to_iso3",
            "component",
            "border_road",
            "corridor_name",
            "access_for",
            "length_m",
            "osm_way_id",
            "tag_highway",
            "tag_surface",
            "tag_bridge",
            "tag_maxspeed",
            "tag_lanes",
            "bridge",
            "paved",
            "material",
            "lanes",
            "asset_type",
            "geometry",
        ]
    ]

    print(roads_nodes.columns)
    roads_nodes = roads_nodes[["id", "iso3", "component", "geometry"]]

    # Save files

    roads_edges = gpd.GeoDataFrame(roads_edges, geometry="geometry", crs="EPSG:4326")
    roads_nodes = gpd.GeoDataFrame(roads_nodes, geometry="geometry", crs="EPSG:4326")

    roads_nodes.to_file(output_network, layer="nodes", driver="GPKG")
    roads_edges.to_file(output_network, layer="edges", driver="GPKG")

    roads_nodes.to_parquet(output_nodes)
    roads_edges.to_parquet(output_edges)


if __name__ == "__main__":
    main()
