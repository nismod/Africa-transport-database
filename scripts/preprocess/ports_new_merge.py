from math import asin, cos, radians, sin, sqrt

import click
import geopandas as gpd
import igraph as ig
import numpy as np
import pandas as pd
from haversine import haversine
from shapely.geometry import LineString
from tqdm import tqdm

from aftdb.utils import (
    geodesic_lengths,
    in_scope_parts,
    network_od_path_estimations,
    sjoin_nearest_geodesic,
)

tqdm.pandas()


def add_lines2(x, nodes_df, from_col, to_col):
    from_id = x[from_col]
    to_id = x[to_col]

    from_point = nodes_df[nodes_df["id"] == from_id]
    to_point = nodes_df[nodes_df["id"] == to_id]

    if from_point.empty:
        print(f"Missing from_id: {from_id}")
    if to_point.empty:
        print(f"Missing to_id: {to_id}")

    if not from_point.empty and not to_point.empty:
        return LineString([from_point.geometry.values[0], to_point.geometry.values[0]])
    else:
        return None


def haversine_distance(point1, point2):
    """
    Calculate the great circle distance between two points
    on the earth (specified in decimal degrees)
    """
    lon1, lat1 = point1.bounds[0], point1.bounds[1]
    lon2, lat2 = point2.bounds[0], point2.bounds[1]

    # convert decimal degrees to radians
    lon1, lat1, lon2, lat2 = map(radians, [lon1, lat1, lon2, lat2])

    # haversine formula
    dlon = lon2 - lon1
    dlat = lat2 - lat1
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    c = 2 * asin(sqrt(a))
    r = 6371  # Radius of earth in kilometers
    return c * r


def modify_distance(x):
    if x["length"] < 355 and x["distance"] < 40075:
        return x["distance"]
    else:
        start = x.geometry.coords[0]
        end = x.geometry.coords[-1]
        return haversine(
            (round(start[1], 2), round(start[0], 2)),
            (round(end[1], 2), round(end[0], 2)),
        )


def ckdnearest(gdA, gdB):
    import numpy as np
    from scipy.spatial import cKDTree

    a_coords = np.array(list(zip(gdA.geometry.x, gdA.geometry.y)))
    b_coords = np.array(list(zip(gdB.geometry.x, gdB.geometry.y)))
    btree = cKDTree(b_coords)
    dist, idx = btree.query(a_coords, k=1)
    gdB_nearest = gdB.iloc[idx].reset_index(drop=True)
    gdf = pd.concat(
        [
            gdA.reset_index(drop=True),
            gdB_nearest.add_suffix("_nearest"),
            pd.Series(dist, name="dist"),
        ],
        axis=1,
    )
    return gdf


def match_ports(df1, df2, df1_id_column, df2_id_column, cutoff_distance):
    matches = ckdnearest(df1, df2)

    # Rename back to expected column names
    matches = matches.rename(
        columns={
            f"{df1_id_column}": df1_id_column,
            f"{df2_id_column}_nearest": df2_id_column,
        }
    )

    matches = matches.sort_values(by="dist", ascending=True)
    matches["matches"] = np.where(matches["dist"] <= cutoff_distance, "Y", "N")
    selection = matches[matches["dist"] <= cutoff_distance]
    selection = selection.drop_duplicates(subset=df1_id_column, keep="first")
    matched_ids = list(selection[df1_id_column])

    return selection[[df1_id_column, df2_id_column]], df1[
        ~df1[df1_id_column].isin(matched_ids)
    ]


ID_PREFIX = r"^(port|maritime)(?=\d)"
OIL_TERMINAL = "oil terminal"


def underscore_ids(series):
    """``port12`` -> ``port_12``; IDs that already have the underscore are kept."""
    return series.str.replace(ID_PREFIX, r"\1_", regex=True)


def get_continent(x):
    if x == "AF":
        return "Africa"
    elif x in ("AS", "OC"):
        return "Asia & Pacific"
    elif x == "EU":
        return "Europe"
    elif x == "NA":
        return "North America"
    elif x == "SA":
        return "South America"
    else:
        return x


@click.command()
@click.option("--global-network", required=True, type=click.Path(exists=True))
@click.option("--ports-2025", required=True, type=click.Path(exists=True))
@click.option("--port-calls", required=True, type=click.Path(exists=True))
@click.option("--port-capacity", required=True, type=click.Path(exists=True))
@click.option("--port-turnaround", required=True, type=click.Path(exists=True))
@click.option("--scope", "scope_path", required=True, type=click.Path(exists=True))
@click.option("--output-global-network", required=True, type=click.Path())
@click.option("--output-africa-network", required=True, type=click.Path())
def main(
    global_network,
    ports_2025,
    port_calls,
    port_capacity,
    port_turnaround,
    scope_path,
    output_global_network,
    output_africa_network,
):
    """Merge the 2025 IMF PortWatch port statistics into the maritime network"""
    epsg_meters = 3395  # To convert geometries to measure distances in meters
    # 1. Read the previously created dataset
    df = gpd.read_file(
        global_network,
        layer="nodes",
    )
    df["country"] = df.progress_apply(
        lambda x: str(x["name"]).split("_")[1] if "_" in str(x["name"]) else x["name"],
        axis=1,
    )
    df["name"] = df.progress_apply(
        lambda x: str(x["name"]).split("_")[0] if "_" in str(x["name"]) else x["name"],
        axis=1,
    )
    df["continent"] = df["Continent_Code"].progress_apply(lambda x: get_continent(x))
    df_edges = gpd.read_file(
        global_network,
        layer="edges",
    )
    df_new = gpd.read_file(ports_2025)
    maritime_values_calls = pd.read_csv(port_calls)
    maritime_values_cap = pd.read_csv(port_capacity)
    maritime_values_turn = pd.read_csv(port_turnaround)

    merged_gdf = df_new.merge(
        maritime_values_calls, on="portid", how="left", suffixes=("", "_csv")
    )
    merged_gdf = merged_gdf.merge(
        maritime_values_cap, on="portid", how="left", suffixes=("", "_csv")
    )
    merged_gdf = merged_gdf.merge(
        maritime_values_turn, on="portid", how="left", suffixes=("", "_csv")
    )

    # Standardize merged_gdf
    merged_gdf = merged_gdf.rename(columns={"port_name": "name", "ISO3": "iso3"})
    merged_gdf["infra"] = "port"
    # PortWatch floating storage and offloading units (``fso*``) are offshore
    # oil-loading buoys, not freight ports. Keep them as maritime-only nodes:
    # they are not merged with nearby ports, do not get land transfers
    # (multi_modal_edges_creation links infra == "port" only) and are not part
    # of the port-to-port route selection.
    oil_terminals = merged_gdf["portid"].astype(str).str.startswith("fso")
    merged_gdf.loc[oil_terminals, "infra"] = OIL_TERMINAL
    merged_gdf.drop(columns=["country_csv", "ISO3_csv"], inplace=True, errors="ignore")

    # Ensure both GeoDataFrames are in the same CRS
    merged_gdf = merged_gdf.to_crs(epsg=epsg_meters)
    df = df.to_crs(epsg=epsg_meters)
    port_df = df[df["infra"] == "port"]

    # Perform spatial join: 'left' to keep all rows from df
    terminal_rows = merged_gdf["infra"] == OIL_TERMINAL
    left_join = pd.concat(
        [
            sjoin_nearest_geodesic(merged_gdf[~terminal_rows], port_df, 3000),
            # Same columns, but never matched to a port.
            gpd.sjoin_nearest(
                merged_gdf[terminal_rows], port_df, how="left", max_distance=1e-9
            ),
        ]
    )

    # Perform spatial join: 'right' to keep all rows from merged_gdf
    right_join = sjoin_nearest_geodesic(port_df, merged_gdf[~terminal_rows], 3000)

    # Now union the two (include only unmatched rows from the right join)
    # Filter rows in right_join where df index is missing => unmatched
    unmatched_right = right_join[right_join.index_right.isna()].drop(
        columns="index_right"
    )

    # Combine both sets
    nodes_merged = pd.concat(
        [
            left_join,
            unmatched_right,
            df[df["infra"] != "port"][["id", "infra", "geometry"]],
        ],
        ignore_index=True,
    )

    # Convert to GeoDataFrame again with correct CRS
    nodes_merged = gpd.GeoDataFrame(nodes_merged, geometry="geometry", crs=epsg_meters)
    nodes_merged["infra_left"] = nodes_merged["infra_left"].fillna(
        nodes_merged["infra_right"]
    )
    nodes_merged["infra_left"] = nodes_merged["infra_left"].fillna(
        nodes_merged["infra"]
    )
    nodes_merged["iso3_left"] = nodes_merged["iso3_left"].fillna(
        nodes_merged["iso3_right"]
    )
    nodes_merged["country_left"] = nodes_merged["country_left"].fillna(
        nodes_merged["country_right"]
    )
    nodes_merged["continent_left"] = nodes_merged["continent_left"].fillna(
        nodes_merged["continent_right"]
    )
    nodes_merged["portname"] = nodes_merged["portname"].fillna(nodes_merged["name"])
    nodes_merged["portid"] = nodes_merged["portid"].fillna(nodes_merged["id"])
    nodes_merged.drop(
        columns=["name", "iso3_right", "infra_right", "infra", "id"],
        inplace=True,
        errors="ignore",
    )
    nodes_merged.rename(
        columns={
            "portid": "id",
            "infra_left": "infra",
            "portname": "name",
            "iso3_left": "iso3",
            "country_left": "country",
            "continent_left": "continent",
        },
        inplace=True,
    )

    nodes_merged = gpd.GeoDataFrame(nodes_merged, geometry="geometry", crs=epsg_meters)
    nodes_merged["vessel_cou"] = nodes_merged["vessel_cou"].fillna(0)
    nodes_merged = nodes_merged.sort_values(by="vessel_cou", ascending=False)
    nodes_merged = nodes_merged.drop_duplicates(subset=["id"], keep="first")

    """Remove the edges which contain nodes not found in the node list
    """
    connected = nodes_merged["infra"].isin(["port", OIL_TERMINAL])
    # PortWatch-only ports (Melilla, Porto Santo) carry their own continent.
    nodes_merged.loc[
        in_scope_parts(gpd.GeoSeries(nodes_merged.geometry.values, crs=nodes_merged.crs), scope_path),
        "continent",
    ] = "Africa"
    nodes = nodes_merged[connected & (nodes_merged["continent"] == "Africa")][
        "id"
    ].values.tolist()
    print(len(nodes))
    new_nodes = nodes
    print(df_edges)
    df_edges = df_edges[
        ~(df_edges["from_id"].isin(nodes) | df_edges["to_id"].isin(nodes))
    ]
    print(df_edges)

    df_origins = nodes_merged[connected & nodes_merged["id"].isin(new_nodes)][
        ["id", "infra", "geometry"]
    ]
    print(df_origins)
    df_origins.rename(columns={"id": "from_id"}, inplace=True)
    left_join = gpd.sjoin_nearest(
        df_origins,
        nodes_merged[~connected][["id", "infra", "geometry"]],
        how="left",
    )
    left_join.drop("index_right", axis=1, inplace=True)
    left_join.rename(
        columns={
            "infra_left": "from_infra",
            "infra_right": "to_infra",
            "geometry": "from_geometry",
        },
        inplace=True,
    )

    left_join = pd.merge(
        left_join,
        nodes_merged[~connected][["id", "geometry"]],
        on="id",
        how="left",
    )
    left_join.rename(columns={"id": "to_id", "geometry": "to_geometry"}, inplace=True)

    left_join["geometry"] = left_join.progress_apply(
        lambda x: LineString([x.from_geometry, x.to_geometry]), axis=1
    )
    left_join.drop(["from_geometry", "to_geometry"], axis=1, inplace=True)

    left_join = gpd.GeoDataFrame(
        left_join, geometry="geometry", crs=f"EPSG:{epsg_meters}"
    )
    left_join = left_join.to_crs(epsg=4326)
    print(left_join)

    right_join = left_join.copy()
    right_join.columns = ["to_id", "to_infra", "from_id", "from_infra", "geometry"]

    df_edges = pd.concat([df_edges, left_join, right_join], axis=0, ignore_index=True)
    df_edges.drop("id", axis=1, inplace=True)

    for column in ("from_id", "to_id"):
        df_edges[column] = underscore_ids(df_edges[column])

    port_edges = gpd.GeoDataFrame(df_edges, geometry="geometry", crs="EPSG:4326")

    port_edges["id"] = port_edges.index.values.tolist()
    port_edges["id"] = port_edges.progress_apply(
        lambda x: f"maritimeroute_{x.id}", axis=1
    )
    port_edges["length_degree"] = port_edges.geometry.length
    # Geodesic route length; segments crossing the antimeridian are measured
    # the short way round, so no special case is needed.
    port_edges["distance"] = 0.001 * geodesic_lengths(port_edges.geometry)
    port_edges["distance_km"] = port_edges["distance"]
    port_edges.to_file(
        output_global_network,
        layer="edges",
        driver="GPKG",
    )

    nodes_merged["id"] = underscore_ids(nodes_merged["id"])
    nodes_merged.to_file(
        output_global_network,
        layer="nodes",
        driver="GPKG",
    )

    # Get the ports for AFRICA

    port_edges = gpd.read_file(
        output_global_network,
        layer="edges",
    )
    port_nodes = gpd.read_file(
        output_global_network,
        layer="nodes",
    )
    global_edges = port_edges[["from_id", "to_id", "id", "distance"]]
    africa_ports = port_nodes[port_nodes["continent"] == "Africa"]
    G = ig.Graph.TupleList(
        global_edges.itertuples(index=False), edge_attrs=list(global_edges.columns)[2:]
    )

    all_edges = []
    africa_nodes = africa_ports[africa_ports["infra"] == "port"]["id"].values.tolist()

    for o in range(len(africa_nodes) - 1):
        origin = africa_nodes[o]
        destinations = africa_nodes[o + 1 :]
        e, _ = network_od_path_estimations(G, origin, destinations, "distance", "id")
        all_edges += e

    all_edges = list({item for sublist in all_edges for item in sublist})
    all_edges = list(set(all_edges))
    terminals = africa_ports[africa_ports["infra"] == OIL_TERMINAL]["id"]
    terminal_links = port_edges["from_id"].isin(terminals) | port_edges[
        "to_id"
    ].isin(terminals)
    africa_edges = port_edges[port_edges["id"].isin(all_edges) | terminal_links][
        ["from_id", "to_id"]
    ]
    dup_df = africa_edges.copy()
    dup_df[["from_id", "to_id"]] = dup_df[["to_id", "from_id"]]
    africa_edges = pd.concat([africa_edges, dup_df], axis=0, ignore_index=True)
    africa_edges = africa_edges.drop_duplicates(
        subset=["from_id", "to_id"], keep="first"
    )
    africa_edges = gpd.GeoDataFrame(
        pd.merge(africa_edges, port_edges, how="left", on=["from_id", "to_id"]),
        geometry="geometry",
        crs="EPSG:4326",
    )

    all_nodes = list(
        set(
            africa_edges["from_id"].values.tolist()
            + africa_edges["to_id"].values.tolist()
        )
    )
    africa_nodes = port_nodes[port_nodes["id"].isin(all_nodes)]

    africa_edges = africa_edges[
        ["id", "from_id", "to_id", "from_infra", "to_infra", "distance", "geometry"]
    ]
    africa_edges = africa_edges.rename(columns={"distance": "distance_km"})

    africa_nodes = africa_nodes[
        [
            "id",
            "name",
            "fullname",
            "infra",
            "country",
            "iso3",
            "vessel_cou",
            "vessel_c_1",
            "vessel_c_2",
            "vessel_c_3",
            "vessel_c_4",
            "vessel_c_5",
            "industry_t",
            "industry_1",
            "industry_2",
            "share_coun",
            "share_co_1",
            "call_container",
            "call_drybulk",
            "call_generalcargo",
            "call_roro",
            "call_tanker",
            "capacity_container",
            "capacity_drybulk",
            "capacity_generalcargo",
            "capacity_roro",
            "capacity_tanker",
            "time_container",
            "time_drybulk",
            "time_generalcargo",
            "time_roro",
            "time_tanker",
            "geometry",
        ]
    ]
    africa_nodes = africa_nodes.rename(
        columns={
            "vessel_cou": "vessel_count_total",
            "vessel_c_1": "vessel_count_container",
            "vessel_c_2": "vessel_count_drybulk",
            "vessel_c_3": "vessel_count_generalcargo",
            "vessel_c_4": "vessel_count_roro",
            "vessel_c_5": "vessel_count_tanker",
            "industry_t": "industry_top1",
            "industry_1": "industry_top2",
            "industry_2": "industry_top3",
            "share_coun": "share_country_maritime_import",
            "share_co_1": "share_country_maritime_export",
            "capacity_container": "capacity_container_tons",
            "capacity_drybulk": "capacity_drybulk_tons",
            "capacity_generalcargo": "capacity_generalcargo_tons",
            "capacity_roro": "capacity_roro_tons",
            "capacity_tanker": "capacity_tanker_tons",
            "time_container": "time_container_h",
            "time_drybulk": "time_drybulk_h",
            "time_generalcargo": "time_generalcargo_h",
            "time_roro": "time_roro_h",
            "time_tanker": "time_tanker_h",
        }
    )

    # Publish nodes in EPSG:4326 like every other layer (they were World Mercator).
    africa_nodes = africa_nodes.to_crs(epsg=4326)
    africa_nodes.to_file(
        output_africa_network,
        layer="nodes",
        driver="GPKG",
    )
    africa_edges.to_file(
        output_africa_network,
        layer="edges",
        driver="GPKG",
    )
    print("Africa maritime network created successfully.")


if __name__ == "__main__":
    main()
