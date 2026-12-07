import json
from collections import defaultdict
from pathlib import Path

import click
import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from tqdm import tqdm

from aftdb.io import read_layer
from aftdb.utils import (
    ckdnearest,
    components,
    create_igraph_from_dataframe,
    network_od_path_estimations,
)

tqdm.pandas()


def read_selected_geoparquet(path, column, values):
    """Filter bounded batches without a huge dataset-wide Arrow predicate."""
    selected_ids = set(values)
    source = pq.ParquetFile(path)
    schema = source.schema_arrow
    geo = json.loads(schema.metadata[b"geo"])
    geometry_column = geo["primary_column"]
    batches = []
    scanned = retained = 0
    for batch in source.iter_batches(batch_size=100_000):
        mask = pa.array(
            [value in selected_ids for value in batch.column(column).to_pylist()]
        )
        selected = batch.filter(mask)
        if len(selected):
            batches.append(selected)
            retained += len(selected)
        scanned += len(batch)
        if scanned % 1_000_000 == 0:
            print(f"Scanned {scanned:,} rows; retained {retained:,}", flush=True)
    table = pa.Table.from_batches(batches, schema=schema)
    frame = table.drop([geometry_column]).to_pandas()
    crs = geo["columns"][geometry_column]["crs"]
    frame[geometry_column] = gpd.GeoSeries.from_wkb(
        table[geometry_column].to_numpy(), crs=crs
    )
    return gpd.GeoDataFrame(frame, geometry=geometry_column, crs=crs)


def select_country_roads(country_roads, targets, main_road_types):
    """Retain the original POI-to-main-road paths without repeated full scans."""
    graph = create_igraph_from_dataframe(
        country_roads[["from_id", "to_id", "id", "length_m"]]
    )
    clustering = graph.connected_components()
    membership = dict(zip(graph.vs["name"], clustering.membership))
    targets_by_component = defaultdict(list)
    for target in targets:
        if target in membership:
            targets_by_component[membership[target]].append(target)
    edge_groups = country_roads.groupby(
        country_roads.from_id.map(membership), sort=False
    ).indices
    vertices_by_component = {component: [] for component in targets_by_component}
    for vertex, component in enumerate(clustering.membership):
        if component in vertices_by_component:
            vertices_by_component[component].append(vertex)
    selected = []
    for component in sorted(targets_by_component, key=lambda c: -len(edge_groups[c])):
        connected_roads = country_roads.iloc[edge_groups[component]]
        main = connected_roads.loc[connected_roads.tag_highway.isin(main_road_types)]
        if main.empty:
            selected.extend(connected_roads.id.tolist())
        else:
            subgraph = graph.induced_subgraph(vertices_by_component[component])
            paths, _ = network_od_path_estimations(
                subgraph,
                main.from_id.iloc[0],
                targets_by_component[component],
                "length_m",
                "id",
            )
            selected.extend(edge for path in paths for edge in path)
    return selected


@click.command()
@click.option("--population", required=True, type=click.Path(exists=True))
@click.option("--airports", required=True, help="GeoPackage or {layer} GeoParquet template")
@click.option("--maritime", required=True, help="GeoPackage or {layer} GeoParquet template")
@click.option("--iww", required=True, type=click.Path(exists=True))
@click.option("--railways", required=True, type=click.Path(exists=True))
@click.option("--road-edges", required=True, type=click.Path(exists=True))
@click.option("--road-nodes", required=True, type=click.Path(exists=True))
@click.option("--road-country-cache", required=True, type=click.Path(exists=True))
@click.option("--output-nodes", required=True, type=click.Path())
@click.option("--output-edges", required=True, type=click.Path())
@click.option("--output-main-roads", required=True, type=click.Path())
def main(
    population,
    airports,
    maritime,
    iww,
    railways,
    road_edges,
    road_nodes,
    road_country_cache,
    output_nodes,
    output_edges,
    output_main_roads,
):
    """Connect points of interest to the OpenStreetMap road network"""

    epsg_meters = 3395  # To convert geometries to measure distances in meters

    # Read the different location data from different extracts

    location_attributes = [
        {
            "type": "population",
            "data_path": population,
            "layer_name": None,
            "id_column": "city_id",
            "iso_column": "ISO_A3",
            "geometry_type": "Point",
        },
        {
            "type": "airports",
            "data_path": airports,
            "node_type_column": "infra",
            "layer_name": "nodes",
            "node_type": ["airport"],
            "id_column": "id",
            "iso_column": "iso3",
            "geometry_type": "Point",
        },
        {
            "type": "maritime ports",
            "data_path": maritime,
            "layer_name": "nodes",
            "node_type_column": "infra",
            "node_type": ["port"],
            "id_column": "id",
            "iso_column": "iso3",
            "geometry_type": "Point",
        },
        {
            "type": "inland ports",
            "data_path": iww,
            "layer_name": "nodes",
            "node_type_column": "infra",
            "node_type": [
                "IWW port",
                "IWW ferry terminal",
                "IWW pier/dock",
                "IWW yatch club",
                "IWW yacht club",
            ],
            "id_column": "id",
            "iso_column": "iso3",
            "geometry_type": "Point",
        },
        {
            "type": "railways",
            "data_path": railways,
            "layer_name": "nodes",
            "node_type_column": "infra",
            "node_type": ["stop", "station"],
            "id_column": "id",
            "iso_column": "iso3",
            "geometry_type": "Point",
        },
    ]
    # Read the road edges data for Africa

    road_id_column = "id"
    node_id_column = "road_id"
    road_type_column = "tag_highway"
    # Tertiary roads (incl. tertiary_link, folded into tertiary by
    # osm_road_network.py) are part of the published network. Lower classes
    # only enter through the POI access paths below.
    main_road_types = ["trunk", "motorway", "primary", "secondary", "tertiary"]
    main_roads = pq.read_table(
        road_edges,
        columns=[road_id_column],
        filters=[(road_type_column, "in", main_road_types)],
    )[road_id_column].to_pylist()

    all_point_locations_df = []
    all_polygon_locations_df = []
    countries = []
    for location in location_attributes:
        id_col = location["id_column"]
        iso_col = location["iso_column"]
        location_df = read_layer(location["data_path"], location["layer_name"])
        if location["type"] in (
            "maritime ports",
            "inland ports",
            "railways",
            "airports",
        ):
            location_df = location_df[
                location_df[location["node_type_column"]].isin(location["node_type"])
            ]
        elif location["type"] in ("population"):
            location_df = location_df[location_df["CONTINENT"] == "Africa"]
        location_df = location_df.to_crs(epsg=epsg_meters)
        location_df = location_df[[id_col, iso_col, "geometry"]]
        location_df.rename(
            columns={id_col: "location_id", iso_col: "location_iso"}, inplace=True
        )
        countries += list(set(location_df["location_iso"].values.tolist()))
        if location["geometry_type"] == "Point":
            all_point_locations_df.append(location_df)
        elif location["geometry_type"] == "Polygon":
            all_polygon_locations_df.append(location_df)

    connection_type = {"Point": pd.DataFrame(), "Polygon": pd.DataFrame()}
    if len(all_point_locations_df) > 0:
        all_point_locations_df = gpd.GeoDataFrame(
            pd.concat(all_point_locations_df, axis=0, ignore_index=True),
            geometry="geometry",
            crs=f"EPSG:{epsg_meters}",
        )
        connection_type["Point"] = all_point_locations_df
    if len(all_polygon_locations_df) > 0:
        all_polygon_locations_df = gpd.GeoDataFrame(
            pd.concat(all_polygon_locations_df, axis=0, ignore_index=True),
            geometry="geometry",
            crs=f"EPSG:{epsg_meters}",
        )
        connection_type["Polygon"] = all_polygon_locations_df

    countries = sorted({code for code in countries if isinstance(code, str) and code})
    nearest_roads = []
    for m_c in sorted(countries):
        folder = Path(road_country_cache) / m_c
        if not folder.exists():
            print(f"* No source roads for country - {m_c}", flush=True)
            continue
        country_roads = gpd.read_parquet(folder / "edges.parquet").to_crs(
            epsg=epsg_meters
        )
        country_nodes = gpd.read_parquet(folder / "nodes.parquet").to_crs(
            epsg=epsg_meters
        )
        country_nodes.rename(columns={"id": node_id_column}, inplace=True)
        if len(country_roads.index) > 0:
            targets = []
            for key, location_df in connection_type.items():
                if len(location_df.index) > 0:
                    location_df = location_df[location_df["location_iso"] == m_c]
                    if len(location_df.index) > 0:
                        if key == "Polygon":
                            # intersect pop and other infrastructures with roads first to find which other infrastructures have roads on them
                            loc_intersects = gpd.sjoin_nearest(
                                location_df,
                                country_roads[
                                    [road_id_column, road_type_column, "geometry"]
                                ],
                                how="left",
                            ).reset_index()
                            # get the intersected roads which are not the main roads
                            selected_edges = list(
                                set(loc_intersects[road_id_column].values.tolist())
                            )
                            polygon_roads = country_roads[
                                country_roads[road_id_column].isin(selected_edges)
                            ]
                            targets += list(
                                set(
                                    polygon_roads.from_id.values.tolist()
                                    + polygon_roads.to_id.values.tolist()
                                )
                            )

                            del selected_edges, polygon_roads
                        else:
                            loc_intersects = ckdnearest(
                                location_df, country_nodes[[node_id_column, "geometry"]]
                            )
                            targets += list(
                                set(loc_intersects[node_id_column].tolist())
                            )
                        del loc_intersects

            if len(targets) > 0:
                targets = list(set(targets))
                nearest_roads.extend(
                    select_country_roads(country_roads, targets, main_road_types)
                )

        print(f"* Done with country - {m_c}")

    nearest_roads = list(set(nearest_roads + main_roads))
    print(f"Reading {len(nearest_roads):,} selected roads", flush=True)
    nearest_roads = read_selected_geoparquet(road_edges, road_id_column, nearest_roads)
    nearest_roads = nearest_roads.to_crs(epsg=4326)
    connected_nodes = list(
        set(nearest_roads.from_id.values.tolist() + nearest_roads.to_id.values.tolist())
    )
    nearest_nodes = read_selected_geoparquet(road_nodes, "id", connected_nodes)
    nearest_nodes = nearest_nodes.to_crs(epsg=4326)

    edges = nearest_roads[
        [
            "from_id",
            "to_id",
            "id",
            "osm_way_id",
            "from_iso_a3",
            "to_iso_a3",
            "tag_highway",
            "tag_surface",
            "tag_bridge",
            "tag_maxspeed",
            "tag_lanes",
            "bridge",
            "paved",
            "material",
            "lanes",
            "length_m",
            "asset_type",
            "geometry",
        ]
    ]
    """Find the network components
    """
    edges, nearest_nodes = components(edges, nearest_nodes, node_id_column="id")

    """Assign border roads
    """
    edges["border_road"] = np.where(edges["from_iso_a3"] == edges["to_iso_a3"], 0, 1)

    nearest_nodes = gpd.GeoDataFrame(
        nearest_nodes, geometry="geometry", crs="EPSG:4326"
    )

    edges = gpd.GeoDataFrame(edges, geometry="geometry", crs="EPSG:4326")

    nearest_nodes.to_parquet(output_nodes)
    edges.to_parquet(output_edges)

    nearest_nodes.to_file(
        output_main_roads,
        layer="nodes",
        driver="GPKG",
    )
    edges.to_file(
        output_main_roads,
        layer="edges",
        driver="GPKG",
    )


if __name__ == "__main__":
    main()
