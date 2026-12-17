import click
import geopandas as gpd
from tqdm import tqdm

tqdm.pandas()

from aftdb.io import read_layer, write_layer


@click.command()
@click.option("--ourairports", required=True, type=click.Path(exists=True))
@click.option("--airport-network", required=True, help="GeoPackage or {layer} GeoParquet template")
@click.option("--output-ourairports", required=True, type=click.Path())
@click.option("--output-network", required=True, help="GeoPackage or {layer} GeoParquet template")
def main(ourairports, airport_network, output_ourairports, output_network):
    """Filter the OurAirports layer to the airports already in the network"""
    df_airports_ourairports = gpd.read_file(ourairports)

    df_airports_nodes = read_layer(airport_network, "nodes")
    df_airports_edges = read_layer(airport_network, "edges")

    df_airports_ourairports = df_airports_ourairports.to_crs(epsg=4326)

    df_airports_ourairports_filtered = df_airports_ourairports[
        df_airports_ourairports["iata_code"].isin(df_airports_nodes["Orig"])
    ]
    df_airports_nodes.rename(columns={"Orig": "iata_code"}, inplace=True)

    df_airports_ourairports_filtered = df_airports_ourairports_filtered.to_crs(
        epsg=4326
    )

    df_airports_nodes = df_airports_nodes.to_crs(epsg=4326)
    df_airports_edges = df_airports_edges.to_crs(epsg=4326)

    print(df_airports_nodes)
    print(df_airports_ourairports_filtered)

    df_airports_ourairports_filtered.to_file(
        output_ourairports,
        layer="nodes",
        driver="GPKG",
    )

    write_layer(df_airports_nodes, output_network, "nodes")
    write_layer(df_airports_edges, output_network, "edges")


if __name__ == "__main__":
    main()
