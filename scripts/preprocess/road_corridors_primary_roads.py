import json
from pathlib import Path

import click
import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from pyproj import Geod
from shapely.geometry import LineString
from tqdm import tqdm

from aftdb.boundaries import BoundaryIndex, assign_iso3, read_boundaries
from aftdb.corridors import (
    concat,
    exclude_rows,
    route_legs,
    routing_cost,
    snap_waypoints,
)
from aftdb.utils import components

tqdm.pandas()
GEOD = Geod(ellps="WGS84")


@click.command()
@click.option("--road-edges", required=True, type=click.Path(exists=True))
@click.option("--road-nodes", required=True, type=click.Path(exists=True))
@click.option("--corridors", required=True, type=click.Path(exists=True))
@click.option("--country-cache", required=True, type=click.Path(exists=True))
@click.option("--boundaries", required=True, type=click.Path(exists=True))
@click.option("--authored-edits", required=True, type=click.Path(exists=True))
@click.option("--output-nodes", required=True, type=click.Path())
@click.option("--output-edges", required=True, type=click.Path())
@click.option("--output-legs", required=True, type=click.Path())
def main(
    road_edges,
    road_nodes,
    corridors,
    country_cache,
    boundaries,
    authored_edits,
    output_nodes,
    output_edges,
    output_legs,
):
    """Route the named road corridors and merge the routes into the road network

    Each waypoint pair is routed on the selected network plus the full OSM
    topology (all classes) of the countries at its two ends, with lower road
    classes penalised (aftdb.corridors.CLASS_PENALTY). Edges a route uses that
    are not yet in the selected network are added to it.
    """
    road_id_column = "id"
    node_id_column = "id"
    cache = Path(country_cache)

    road_edges_df = gpd.read_parquet(road_edges).drop(
        columns=["component", "border_road"], errors="ignore"
    )
    road_nodes_df = gpd.read_parquet(road_nodes).drop(
        columns=["component"], errors="ignore"
    )
    selected_ids = set(road_edges_df[road_id_column])

    with open(authored_edits, encoding="utf8") as fh:
        authored = json.load(fh)
    corridor_df = exclude_rows(
        pd.read_excel(corridors),
        authored.get("road_corridor_exclusions", []),
        Path(corridors).name,
    )
    countries = read_boundaries(boundaries)
    country_index = BoundaryIndex(countries)
    ends = {}
    for end in ("start", "end"):
        points = gpd.GeoDataFrame(
            geometry=gpd.points_from_xy(
                corridor_df[f"{end}_longitude"], corridor_df[f"{end}_latitude"]
            ),
            crs=4326,
            index=corridor_df.index,
        )
        ends[end] = points
        corridor_df[f"{end}_iso3"] = assign_iso3(points, country_index).iso3.to_numpy()
    # One routing graph: the selected network plus the full topology (all
    # classes) of every country a corridor leg could pass through: those
    # within a quarter of the leg length (at least 1 degree) of its straight line.
    corridors_lines = gpd.GeoSeries(
        [
            LineString([a, b]).buffer(max(1.0, 0.25 * a.distance(b)))
            for a, b in zip(ends["start"].geometry, ends["end"].geometry)
        ],
        crs=4326,
    )
    crossed = set(
        countries.iloc[
            countries.sindex.query(corridors_lines, predicate="intersects")[1]
        ].iso3
    )
    leg_countries = sorted(
        {c for c in crossed | set(corridor_df.start_iso3) | set(corridor_df.end_iso3)
         if (cache / c).exists()}
    )
    columns = ["id", "from_id", "to_id", "tag_highway", "length_m"]
    full = pd.concat(
        [
            pq.read_table(cache / c / "edges.parquet", columns=columns).to_pandas()
            for c in leg_countries
        ]
        + [pd.DataFrame(road_edges_df[columns])],
        ignore_index=True,
    ).drop_duplicates("id")
    full["cost"] = routing_cost(full)
    print(f"Routing graph: {len(full):,} edges over {len(leg_countries)} countries")

    # Snap each waypoint to the nearest node with an incident routing edge in
    # its own country (or in the selected network).
    connected = pd.Index(pd.unique(np.concatenate([full.from_id, full.to_id])))
    nodes_by_country = {}
    for c in leg_countries:
        nodes = gpd.read_parquet(cache / c / "nodes.parquet", columns=["id", "geometry"])
        nodes_by_country[c] = nodes[nodes.id.isin(connected)]
    snapped = {}
    for end in ("start", "end"):
        ids = pd.Series(index=corridor_df.index, dtype=object)
        for c, rows in corridor_df.groupby(f"{end}_iso3"):
            candidates = nodes_by_country.get(c, road_nodes_df[["id", "geometry"]])
            ids.loc[rows.index] = snap_waypoints(ends[end].loc[rows.index], candidates)
        snapped[end] = ids
    # Search no further than four times the straight-line distance (plus 20 km
    # for short legs), in penalised metres.
    _, _, straight = GEOD.inv(
        ends["start"].geometry.x.values,
        ends["start"].geometry.y.values,
        ends["end"].geometry.x.values,
        ends["end"].geometry.y.values,
    )
    limits = 4 * straight + 20_000
    paths = route_legs(full, list(zip(snapped["start"], snapped["end"])), limits)
    lengths = full.set_index("id").length_m

    roads_with_corridors = []
    new_ids = set()
    legs = []
    for (index, row), source, target, path in zip(
        corridor_df.iterrows(), snapped["start"], snapped["end"], paths
    ):
        roads_with_corridors += [(edge, row.corridor_name) for edge in path]
        new = [edge for edge in path if edge not in selected_ids]
        new_ids.update(new)
        legs.append(
            {
                "workbook_row": index + 2,
                "corridor_name": row.corridor_name,
                "start_location": row.start_location,
                "end_location": row.end_location,
                "start_iso3": row.start_iso3,
                "end_iso3": row.end_iso3,
                "source_id": source,
                "target_id": target,
                "routed": bool(path),
                "route_km": round(lengths.loc[path].sum() / 1000, 2),
                "added_km": round(lengths.loc[new].sum() / 1000, 2),
            }
        )
    del full

    legs = pd.DataFrame(legs)
    legs.to_csv(output_legs, index=False)
    print(
        f"{legs.routed.sum()}/{len(legs)} legs routed; "
        f"{len(new_ids):,} edges ({legs.added_km.sum():,.0f} km, counted per leg) added"
    )
    if new_ids:
        additions = concat(
            [
                gpd.read_parquet(
                    cache / c / "edges.parquet", filters=[("id", "in", list(new_ids))]
                )
                for c in leg_countries
            ]
        ).drop_duplicates(road_id_column)
        endpoints = set(additions.from_id) | set(additions.to_id)
        added_nodes = [
            nodes[nodes.id.isin(endpoints)] for nodes in nodes_by_country.values()
        ]
        road_edges_df = concat(
            [road_edges_df, additions[[c for c in road_edges_df.columns if c in additions]]]
        )
        road_nodes_df = concat([road_nodes_df] + added_nodes).drop_duplicates(
            node_id_column
        )

    roads_with_corridors = pd.DataFrame(
        roads_with_corridors, columns=["id", "corridor_name"]
    )

    # Could be possible that a road might have multiple corridors
    roads_with_corridors = (
        roads_with_corridors.groupby("id").agg({"corridor_name": list}).reset_index()
    )

    # This will covert values from a list to a string seperated by /
    # Example: ['a','b','c'] becomes 'a/b/c'
    roads_with_corridors["corridor_name"] = roads_with_corridors[
        "corridor_name"
    ].progress_apply(lambda a: "/".join(sorted(set(a))))

    road_edges_df = pd.merge(road_edges_df, roads_with_corridors, how="left", on=["id"])

    connected_nodes = list(
        set(road_edges_df.from_id.values.tolist() + road_edges_df.to_id.values.tolist())
    )
    nearest_nodes = road_nodes_df[road_nodes_df[node_id_column].isin(connected_nodes)]
    nearest_nodes.rename(columns={node_id_column: "id"}, inplace=True)

    """Find the network components
    """
    edges = road_edges_df[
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
            "corridor_name",
            "access_for",
            "geometry",
        ]
    ]
    edges, nearest_nodes = components(edges, nearest_nodes, node_id_column="id")

    edges["border_road"] = np.where(edges["from_iso_a3"] == edges["to_iso_a3"], 0, 1)

    nearest_nodes = gpd.GeoDataFrame(
        nearest_nodes, geometry="geometry", crs="EPSG:4326"
    )

    edges = gpd.GeoDataFrame(edges, geometry="geometry", crs="EPSG:4326")

    nearest_nodes.to_parquet(output_nodes)
    edges.to_parquet(output_edges)


if __name__ == "__main__":
    main()
