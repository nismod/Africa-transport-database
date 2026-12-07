import json

# (1) Merge three datasets; (2)Add ISO3 (4) extract non_intersected
import re
from pathlib import Path

import click
import geopandas as gpd
import igraph as ig
import numpy as np
import pandas as pd
from shapely.geometry import LineString
from tqdm import tqdm

from aftdb import ids
from aftdb.boundaries import BoundaryIndex, assign_iso3, in_scope_parts, read_boundaries
from aftdb.geo import geodesic_lengths, nearest_join
from aftdb.ids import prefixed
from aftdb.utils import (
    add_lines,
    ckdnearest,
    network_od_path_estimations,
)

tqdm.pandas()


def match_ports(df1, df2, df1_id_column, df2_id_column, cutoff_distance, keep=()):
    """Nearest-port matches (geodesic metres) and the ``df1`` rows with no
    match within ``cutoff_distance``; ``keep`` IDs always count as unmatched."""
    matches = nearest_join(df1, df2)
    matches = matches.sort_values(by="dist", ascending=True)
    matches["matches"] = np.where(matches["dist"] <= cutoff_distance, "Y", "N")

    selection = matches[matches["dist"] <= cutoff_distance]
    selection = selection.drop_duplicates(subset=df2_id_column, keep="first")
    matched_ids = set(selection[df1_id_column]) - set(keep)
    return matches, df1[~(df1[df1_id_column].isin(matched_ids))]



def onshore_first(ports, country_index):
    """``ports`` with ``iso3``/``country`` set, ports inside a country polygon
    first, then offshore ones, each in source order.

    Generated port IDs follow this order; keeping it keeps the published
    port IDs the same as v3.
    """
    codes = assign_iso3(ports.geometry, country_index)
    ports = ports.assign(iso3=codes.iso3.to_numpy(), country=codes.country.to_numpy())
    order = np.argsort(~codes.contained.to_numpy(), kind="stable")
    return ports.iloc[order].reset_index(drop=True)


@click.command()
@click.option("--global-ports", required=True, type=click.Path(exists=True))
@click.option("--usgs-ports", required=True, type=click.Path(exists=True))
@click.option("--corridor-db", required=True, type=click.Path(exists=True))
@click.option("--africa-adm0", required=True, type=click.Path(exists=True))
@click.option("--maritime-edges", required=True, type=click.Path(exists=True))
@click.option("--suez-network", required=True, type=click.Path(exists=True))
@click.option("--authored-edits", required=True, type=click.Path(exists=True))
@click.option("--scope", "scope_path", required=True, type=click.Path(exists=True))
@click.option("--output-global-network", required=True, type=click.Path())
@click.option("--output-africa-network", required=True, type=click.Path())
def main(
    global_ports,
    usgs_ports,
    corridor_db,
    africa_adm0,
    maritime_edges,
    suez_network,
    authored_edits,
    scope_path,
    output_global_network,
    output_africa_network,
):
    """Match USGS, corridor and global port datasets into the maritime network"""
    cutoff_distance = 6600  # Ports within 6.6 km (geodesic) are the same port
    edits = json.loads(Path(authored_edits).read_text())["ports_kept_separate"]
    kept_separate = [edit["FeatureUID"] for edit in edits]
    # 1. Read USGS data, Global ports dataset, African development corridor datasets
    df_global_ports = gpd.read_file(global_ports)
    df_ports_shp = gpd.read_file(usgs_ports)
    # This contains geometry is wrong, which we will have to convert to Point from Latitude and Longitude values
    df_ports_shp["geom"] = gpd.points_from_xy(
        df_ports_shp["Longitude"], df_ports_shp["Latitude"]
    )
    df_ports_shp.drop("geometry", axis=1, inplace=True)
    df_ports_shp.rename(columns={"geom": "geometry"}, inplace=True)
    df_ports_shp = gpd.GeoDataFrame(df_ports_shp, geometry="geometry", crs="EPSG:4326")
    for edit in edits:
        name = df_ports_shp.loc[df_ports_shp.FeatureUID == edit["FeatureUID"], "FeatureNam"]
        if name.tolist() != [edit["name"]]:
            raise click.ClickException(f"Authored port edit no longer matches: {edit}")

    df_corridor = gpd.read_file(
        corridor_db,
        layer="point",
    )

    # Filter corridor data for "Port" Infrastructure development type
    # Also remove the Inland port, which is far away from the Maritime ports
    # Also remove the Conarky Port which is not properly geolocated in the data
    df_corridor = df_corridor[
        (df_corridor["Infrastructure_development_type"] == "Port")
        & ~(df_corridor["Project_code"].isin(["LTT0002", "KMI0001", "DLC0002"]))
    ]

    _mapping, new_ports_corridor = match_ports(
        df_corridor,
        df_global_ports,
        "Project_code",
        "id",
        cutoff_distance,
    )
    # Save mapping results for further cleaning
    # mapping.to_csv("corridor_port_matches.csv",index=False)

    # Find the nearest port from Corridor to USGG ports
    _mapping, new_ports_corridor = match_ports(
        new_ports_corridor,
        df_ports_shp,
        "Project_code",
        "FeatureUID",
        cutoff_distance,
    )
    # Save mapping results for further cleaning
    # mapping.to_csv("corridor_usgs_matches.csv",index=False)

    # Find the nearest port from USGS ports to the Global ports
    _mapping, new_ports_usgs = match_ports(
        df_ports_shp,
        df_global_ports,
        "FeatureUID",
        "id",
        cutoff_distance,
        keep=kept_separate,
    )
    # mapping = mapping.drop_duplicates(subset="FeatureUID",keep="first")
    # Save mapping results for further cleaning
    # mapping.to_csv("usgs_port_matches.csv",index=False)
    new_ports_usgs = new_ports_usgs.drop_duplicates(subset="FeatureUID", keep="first")

    new_ports_corridor = new_ports_corridor.to_crs(epsg=4326)
    new_ports_usgs = new_ports_usgs.to_crs(epsg=4326)

    country_index = BoundaryIndex(read_boundaries(africa_adm0))
    new_ports_corridor = onshore_first(new_ports_corridor, country_index)
    new_ports_usgs = onshore_first(new_ports_usgs, country_index)
    new_ports_corridor["name"] = new_ports_corridor.progress_apply(
        lambda x: f"{x['Project_name']}_{x['Country']}", axis=1
    )
    new_ports_usgs["name"] = new_ports_usgs.progress_apply(
        lambda x: f"{x['FeatureNam']}_{x['Country']}", axis=1
    )

    new_ports = pd.concat(
        [new_ports_corridor, new_ports_usgs], axis=0, ignore_index=True
    )
    # Get the maximum number of the port node ID because we want to create new nodes in the sequence
    prt = df_global_ports[df_global_ports["infra"] == "port"]
    max_port_id = max(int(re.findall(r"\d+", v)[0]) for v in prt["id"].values.tolist())
    new_ports["id"] = list(max_port_id + 1 + new_ports.index.values)
    new_ports["id"] = prefixed(ids.PORT, new_ports.id)
    new_ports["Continent_Code"] = "AF"
    new_ports["infra"] = "port"

    # Save mapping results for further cleaning
    # new_ports["matches"] = "Y"
    # new_ports.to_csv("new_port_matches.csv",index=False)

    new_ports = gpd.GeoDataFrame(new_ports, geometry="geometry", crs="EPSG:4326")
    # Get the maximum number of the port edges ID because we want to create new edges in the sequence
    port_edges = gpd.read_file(maritime_edges)
    # Find nearest node in pn to every point in non_intersectedcd
    pn = df_global_ports[df_global_ports["infra"] != "port"]
    pn.rename(columns={"id": "to_id"}, inplace=True)
    nearest_nodes = ckdnearest(new_ports[["id", "geometry"]], pn[["to_id", "geometry"]])
    from_node_id = "id"  # ID column in non_intersected
    to_node_id = "to_id"  # ID column in non_intersected
    # Create lines between nearest nodes
    nearest_nodes["geometry"] = nearest_nodes.progress_apply(
        lambda x: add_lines(x, new_ports, pn, from_node_id, to_node_id), axis=1
    )
    nearest_nodes.rename(columns={from_node_id: "from_id"}, inplace=True)
    nearest_nodes["from_infra"] = "port"
    nearest_nodes["to_infra"] = "maritime"
    nearest_nodes = gpd.GeoDataFrame(
        nearest_nodes, geometry="geometry", crs="EPSG:4326"
    )
    nearest_nodes.drop("dist", axis=1, inplace=True)

    port_edges = gpd.GeoDataFrame(
        pd.concat([port_edges, nearest_nodes], axis=0, ignore_index=True),
        geometry="geometry",
        crs="EPSG:4326",
    )

    # Also make the new nodes layer
    port_nodes = gpd.GeoDataFrame(
        pd.concat(
            [
                df_global_ports,
                new_ports[
                    ["id", "infra", "name", "iso3", "Continent_Code", "geometry"]
                ],
            ],
            axis=0,
            ignore_index=True,
        ),
        geometry="geometry",
        crs="EPSG:4326",
    )
    # Remove maritime nodes and add Suez Canal
    remove_nodes = ["maritime2926", "maritime2927"]
    port_nodes = port_nodes[~port_nodes["id"].isin(remove_nodes)]

    port_edges = port_edges[
        ~(
            port_edges["from_id"].isin(remove_nodes)
            | port_edges["to_id"].isin(remove_nodes)
        )
    ]
    # Add the suez canal
    suez_canal_nodes = gpd.read_file(suez_network, layer="nodes")
    suez_canal_edges = gpd.read_file(suez_network, layer="edges")
    edges = [
        port_edges,
        suez_canal_edges[["from_id", "to_id", "from_infra", "to_infra", "geometry"]],
    ]

    # Keep the authored choice of global port/maritime anchors, but locate
    # their canal endpoint in the regenerated network. Historical sequential
    # canal IDs are unstable across OSM snapshots.
    # Bur Said is one of the added ports; its generated ID depends on row
    # order, so find it by name.
    bur_said = new_ports.loc[new_ports.name == "Bur Said_Egypt", "id"]
    if len(bur_said) != 1:
        raise ValueError("Expected exactly one added Bur Said port")
    anchor_ids = [
        bur_said.iloc[0],
        "port192",
        "port71",
        "port321",
        "maritime2917",
        "maritime1606",
    ]
    anchors = port_nodes.loc[
        port_nodes.id.isin(anchor_ids), ["id", "infra", "geometry"]
    ]
    if set(anchors.id) != set(anchor_ids):
        raise ValueError(
            "A required Suez connection anchor is missing from the global ports"
        )
    canal_targets = suez_canal_nodes[["id", "geometry"]].rename(columns={"id": "to_id"})
    suez_lines = nearest_join(anchors, canal_targets).rename(columns={"id": "from_id", "infra": "from_infra"})
    source_geometry = anchors.set_index("id").geometry
    target_geometry = canal_targets.set_index("to_id").geometry
    suez_lines["to_infra"] = "maritime"
    suez_lines["geometry"] = [
        LineString([source_geometry.at[a], target_geometry.at[b]])
        for a, b in zip(suez_lines.from_id, suez_lines.to_id)
    ]
    suez_lines = suez_lines.set_crs(epsg=4326, allow_override=True)
    edges.append(suez_lines[["from_id", "to_id", "from_infra", "to_infra", "geometry"]])

    port_edges = gpd.GeoDataFrame(
        pd.concat(edges, axis=0, ignore_index=True),
        geometry="geometry",
        crs="EPSG:4326",
    )
    # Everything after the first part is the Suez Canal and its anchors.
    suez_rows = port_edges.index >= len(edges[0])

    port_edges["id"] = port_edges.index.values.tolist()
    port_edges["id"] = prefixed(ids.MARITIME_ROUTE, port_edges.id)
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

    # Also make the new nodes layer
    port_nodes = gpd.GeoDataFrame(
        pd.concat(
            [port_nodes, suez_canal_nodes[["id", "infra", "geometry"]]],
            axis=0,
            ignore_index=True,
        ),
        geometry="geometry",
        crs="EPSG:4326",
    )
    # Island parts filed under European countries count as Africa.
    port_nodes.loc[in_scope_parts(port_nodes.geometry, scope_path), "Continent_Code"] = "AF"
    port_nodes.to_file(
        output_global_network,
        layer="nodes",
        driver="GPKG",
    )

    # Get the ports for Africa
    port_edges = gpd.read_file(
        output_global_network,
        layer="edges",
    )
    port_nodes = gpd.read_file(
        output_global_network,
        layer="nodes",
    )
    global_edges = port_edges[["from_id", "to_id", "id", "distance"]]
    G = ig.Graph.TupleList(
        global_edges.itertuples(index=False), edge_attrs=list(global_edges.columns)[2:]
    )

    all_edges = []
    africa_nodes = port_nodes[port_nodes["Continent_Code"] == "AF"][
        "id"
    ].values.tolist()
    for o in range(len(africa_nodes) - 1):
        origin = africa_nodes[o]
        destinations = africa_nodes[o + 1 :]
        e, _ = network_od_path_estimations(G, origin, destinations, "distance", "id")
        all_edges += e

    all_edges = list({item for sublist in all_edges for item in sublist})
    all_edges += port_edges.loc[suez_rows, "id"].values.tolist()
    all_edges = list(set(all_edges))
    africa_edges = port_edges[port_edges["id"].isin(all_edges)][["from_id", "to_id"]]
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

    port_edges = gpd.read_file(
        output_global_network,
        layer="edges",
    )
    port_edges["from_infra"] = port_edges.progress_apply(
        lambda x: re.sub("[^a-zA-Z]+", "", x["from_id"]), axis=1
    )
    port_edges["to_infra"] = port_edges.progress_apply(
        lambda x: re.sub("[^a-zA-Z]+", "", x["to_id"]), axis=1
    )
    port_edges["id"] = port_edges.index.values.tolist()
    port_edges["id"] = prefixed(ids.MARITIME_ROUTE, port_edges.id)
    port_edges["duplicates"] = (
        pd.DataFrame(np.sort(port_edges[["from_id", "to_id"]]))
        .duplicated(keep=False)
        .astype(int)
    )
    u_df = port_edges[port_edges["duplicates"] == 0]
    u_df[["to_id", "from_id"]] = u_df[["from_id", "to_id"]]
    port_edges = gpd.GeoDataFrame(
        pd.concat([port_edges, u_df], axis=0, ignore_index=True),
        geometry="geometry",
        crs="EPSG:4326",
    )
    port_edges.drop("duplicates", axis=1, inplace=True)
    port_edges = port_edges.drop_duplicates(["from_id", "to_id"]).reset_index(drop=True)
    port_edges["id"] = prefixed(ids.MARITIME_ROUTE, range(len(port_edges)))
    port_edges.to_file(
        output_global_network,
        layer="edges",
        driver="GPKG",
    )

    port_edges = gpd.read_file(
        output_africa_network,
        layer="edges",
    )
    port_edges["from_infra"] = port_edges.progress_apply(
        lambda x: re.sub("[^a-zA-Z]+", "", x["from_id"]), axis=1
    )
    port_edges["to_infra"] = port_edges.progress_apply(
        lambda x: re.sub("[^a-zA-Z]+", "", x["to_id"]), axis=1
    )
    port_edges.to_file(
        output_africa_network,
        layer="edges",
        driver="GPKG",
    )


if __name__ == "__main__":
    main()
