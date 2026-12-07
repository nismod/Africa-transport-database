import click
import geopandas as gpd
import pandas as pd
from tqdm import tqdm

from aftdb import ids
from aftdb.ids import prefixed
from aftdb.utils import create_edges_from_nearest_node_joins

tqdm.pandas()


def get_mode_dataframe(
    mode,
    airports,
    maritime,
    iww,
    railways,
    road_nodes,
    rail_status=None,
    rail_to_mode_connection=False,
    rail_facilities=None,
    connection_type="passenger/freight",
):
    if rail_status is None:
        rail_status = ["open", "planned", "construction"]
    if mode == "air":
        nodes = gpd.read_file(
            airports,
            layer="nodes",
        )
        nodes = nodes[nodes["infra"] == "airport"]
    elif mode == "sea":
        nodes = gpd.read_file(
            maritime,
            layer="nodes",
        )
        nodes = nodes[nodes["infra"] == "port"]
    elif mode == "IWW":
        nodes = gpd.read_file(
            iww,
            layer="nodes",
        )
        nodes = nodes[nodes["infra"] != "IWW route"]
    elif mode == "rail":
        rail_edges = gpd.read_file(
            railways,
            layer="edges",
        )
        rail_edges = rail_edges[rail_edges["status"].isin(rail_status)]
        rail_node_ids = list(
            set(
                rail_edges["from_id"].values.tolist()
                + rail_edges["to_id"].values.tolist()
            )
        )
        nodes = gpd.read_file(
            railways,
            layer="nodes",
        )
        nodes = nodes[
            (nodes["id"].isin(rail_node_ids))
            & (nodes["infra"].isin(["stop", "station"]))
        ]

        degree_df = (
            rail_edges[["from_id", "to_id"]]
            .stack()
            .value_counts()
            .rename_axis("id")
            .reset_index(name="degree")
        )
        nodes = pd.merge(nodes, degree_df, how="left", on=["id"])

        if rail_to_mode_connection is True:
            freight_facility_types = rail_facilities
            if connection_type != "passenger":
                nodes = nodes[(nodes["facility"].isin(freight_facility_types))]
            else:
                nodes = nodes[(~nodes["facility"].isin(freight_facility_types))]
    else:
        nodes = gpd.read_parquet(road_nodes)
        nodes.rename(columns={"iso_a3": "iso3"}, inplace=True)

    return nodes


@click.command()
@click.option("--airports", required=True, type=click.Path(exists=True))
@click.option("--maritime", required=True, type=click.Path(exists=True))
@click.option("--iww", required=True, type=click.Path(exists=True))
@click.option("--railways", required=True, type=click.Path(exists=True))
@click.option("--road-nodes", required=True, type=click.Path(exists=True))
@click.option(
    "--access-links",
    required=True,
    type=click.Path(exists=True),
    help="Airport, port and IWW road access links from facility_access.py.",
)
@click.option("--output-multimodal", required=True, type=click.Path())
def main(airports, maritime, iww, railways, road_nodes, access_links, output_multimodal):
    """Create the inter-modal links between sea, inland waterway, rail, air and road"""
    modes = (airports, maritime, iww, railways, road_nodes)
    epsg_meters = 3395  # To convert geometries to measure distances in meters
    from_modes = ["sea", "sea", "IWW", "IWW", "rail", "rail", "air", "air"]
    to_modes = [
        "rail",
        "road",
        "rail",
        "road",
        "road_freight",
        "road_passenger",
        "rail",
        "road",
    ]
    freight_connections = [
        "port",
        "port (dry)",
        "port (inland)",
        "port (river)",
        "road-rail transfer",
        "container terminal",
        "freight terminal",
        "freight marshalling yard",
        "agriculture",
        "coal terminal",
        "food storage",
        "food production",
        "fuel storage",
        "industrial area",
        "manufacturing",
        "military",
        "storage",
    ]
    service_connections = [
        "commodity auctions",
        "engineering",
        "gauge_interchange",
        "marshalling yard",
        "power station",
        "mining",
        "mine railway",
        "quarry",
        "refinery",
        "terminal",
        "utilities",
    ]

    rail_facility_types = {
        "air": ["airport"],
        "sea": ["port"],
        "IWW": ["port (inland)", "port (river)"],
        "road_freight": freight_connections,
        "road_passenger": freight_connections + service_connections,
    }

    # Road access for airports, ports and IWW facilities comes from their OSM
    # areas (facility_access.py), not from a single nearest-node join.
    links = gpd.read_file(access_links).to_crs(epsg=epsg_meters)
    links = links.rename(columns={"mode": "from_infra"})
    links["to_infra"] = "road"
    links["link_type"] = links.from_infra + "-road"
    links["usage_type"] = "freight/passenger"
    road_access = [links]

    multi_df = []
    for idx, (f_m, t_m) in enumerate(zip(from_modes, to_modes)):
        if t_m == "road" and f_m in ("sea", "IWW", "air"):
            continue
        if f_m == "rail":
            if t_m == "road_freight":
                f_df = get_mode_dataframe(
                    f_m,
                    *modes,
                    rail_to_mode_connection=True,
                    connection_type="freight",
                    rail_facilities=rail_facility_types[t_m],
                )
                t_df = get_mode_dataframe(t_m, *modes)

            elif t_m == "road_passenger":
                f_df = get_mode_dataframe(
                    f_m,
                    *modes,
                    rail_to_mode_connection=True,
                    connection_type="passenger",
                    rail_facilities=rail_facility_types[t_m],
                )
                t_df = get_mode_dataframe(t_m, *modes)

        elif t_m == "rail":
            t_df = get_mode_dataframe(
                t_m,
                *modes,
                rail_to_mode_connection=True,
                rail_facilities=rail_facility_types[f_m],
            )
            f_df = get_mode_dataframe(f_m, *modes)
        else:
            f_df = get_mode_dataframe(f_m, *modes)
            t_df = get_mode_dataframe(t_m, *modes)
        f_t_df = create_edges_from_nearest_node_joins(
            f_df.to_crs(epsg=epsg_meters),
            t_df.to_crs(epsg=epsg_meters),
            "id",
            "id",
            "iso3",
            "iso3",
            f_m,
            t_m,
            distance_threshold=3000,
        )
        f_t_df = f_t_df.rename(
            columns={"from_iso_a3": "from_iso3", "to_iso_a3": "to_iso3"}
        )

        f_t_df["usage_type"] = f_t_df["link_type"].apply(
            lambda x: (
                "freight"
                if "_freight" in str(x)
                else "passenger"
                if "_passenger" in str(x)
                else "freight/passenger"
            )
        )
        f_t_df["link_type"] = (
            f_t_df["link_type"]
            .str.replace("_passenger", "", regex=False)
            .str.replace("_freight", "", regex=False)
        )
        f_t_df["to_infra"] = (
            f_t_df["to_infra"]
            .str.replace("_passenger", "", regex=False)
            .str.replace("_freight", "", regex=False)
        )

        print(f_t_df)

        if len(f_t_df) > 0:
            multi_df.append(f_t_df)
            c_t_df = f_t_df[
                [
                    "from_id",
                    "to_id",
                    "from_infra",
                    "to_infra",
                    "from_iso3",
                    "to_iso3",
                    "link_type",
                    "usage_type",
                    "length_m",
                    "geometry",
                ]
            ].copy()
            c_t_df.columns = [
                "to_id",
                "from_id",
                "to_infra",
                "from_infra",
                "to_iso3",
                "from_iso3",
                "link_type",
                "usage_type",
                "length_m",
                "geometry",
            ]
            multi_df.append(c_t_df)

    for f_t_df in road_access:
        multi_df.append(f_t_df)
        reverse = f_t_df.rename(
            columns={
                "from_id": "to_id",
                "to_id": "from_id",
                "from_infra": "to_infra",
                "to_infra": "from_infra",
                "from_iso3": "to_iso3",
                "to_iso3": "from_iso3",
            }
        )
        multi_df.append(reverse)

    multi_df = gpd.GeoDataFrame(
        pd.concat(multi_df, axis=0, ignore_index=True),
        geometry="geometry",
        crs=f"EPSG:{epsg_meters}",
    )
    multi_df = multi_df.to_crs(epsg=4326)
    multi_df["id"] = multi_df.index.values.tolist()
    multi_df["id"] = prefixed(ids.INTERMODAL_EDGE, multi_df.id)

    multi_df = multi_df[
        [
            "id",
            "from_id",
            "to_id",
            "from_infra",
            "to_infra",
            "from_iso3",
            "to_iso3",
            "link_type",
            "usage_type",
            "length_m",
            "geometry",
        ]
    ]

    multi_df.to_file(
        output_multimodal,
        layer="edges",
        driver="GPKG",
    )


if __name__ == "__main__":
    main()
