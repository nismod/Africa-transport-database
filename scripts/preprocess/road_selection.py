"""Select the core road network from the full OSM road topology.

The core network is:

1. every main road (motorway, trunk, primary, secondary, tertiary and their
   links; aftdb.roadgraph.MAIN_CLASSES);
2. the whole road network (all 13 classes) of the island groups listed under
   ``full_road_network`` in africa_scope.json;
3. for each point of interest (city, airport, sea port, IWW facility, rail
   station or stop), the shortest path over the full topology from its
   nearest road node to the network of 1 and 2. Where a point's road
   component has no main road at all, the whole component is taken.

Facility access roads and corridor routes are added in later steps
(facility_access.py, road_corridors.py).
"""

import json

import click
import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from aftdb.geo import NearestLonLat
from aftdb.io import read_layer
from aftdb.roadgraph import (
    MAIN_CLASSES,
    node_refs,
    point_coordinates,
    read_graph,
    read_nodes,
    read_rows,
)

POI_IWW = ["IWW port", "IWW ferry terminal", "IWW pier/dock", "IWW yatch club", "IWW yacht club"]


def read_points(population, airports, maritime, iww, railways):
    """All points of interest, as one lon/lat GeoDataFrame with a ``kind``."""
    sources = [
        ("population", read_layer(population, None), "CONTINENT", ["Africa"]),
        ("airport", read_layer(airports, "nodes"), "infra", ["airport"]),
        ("sea port", read_layer(maritime, "nodes"), "infra", ["port"]),
        ("IWW facility", read_layer(iww, "nodes"), "infra", POI_IWW),
        ("rail station", read_layer(railways, "nodes"), "infra", ["stop", "station"]),
    ]
    frames = []
    for kind, frame, column, values in sources:
        frame = frame[frame[column].isin(values)].to_crs(4326)
        frames.append(gpd.GeoDataFrame({"kind": [kind] * len(frame)}, geometry=frame.geometry.values, crs=4326))
    points = pd.concat(frames, ignore_index=True)
    return points[~points.geometry.is_empty & points.geometry.notna()]


def full_network_refs(nodes_path, scope_path):
    """OSM node IDs inside the scope's ``full_road_network`` areas."""
    with open(scope_path, encoding="utf8") as fh:
        parts = json.load(fh)["full_road_network"]
    table = pq.read_table(
        nodes_path,
        columns=["id", "iso_a3", "geometry"],
        filters=[("iso_a3", "in", sorted({p["iso3"] for p in parts}))],
    )
    iso3 = table["iso_a3"].to_numpy(zero_copy_only=False)
    x, y = point_coordinates(table["geometry"])
    inside = np.zeros(len(iso3), dtype=bool)
    for part in parts:
        mask = iso3 == part["iso3"]
        if "bbox" in part:
            xmin, ymin, xmax, ymax = part["bbox"]
            mask &= (x >= xmin) & (x <= xmax) & (y >= ymin) & (y <= ymax)
        inside |= mask
    return node_refs(table["id"].filter(inside))


@click.command()
@click.option("--edges", required=True, type=click.Path(exists=True), help="Topology edges")
@click.option("--nodes", required=True, type=click.Path(exists=True), help="Topology nodes")
@click.option("--scope", "scope_path", required=True, type=click.Path(exists=True))
@click.option("--population", required=True, type=click.Path(exists=True))
@click.option("--airports", required=True, help="GeoPackage or {layer} GeoParquet template")
@click.option("--maritime", required=True, help="GeoPackage or {layer} GeoParquet template")
@click.option("--iww", required=True, type=click.Path(exists=True))
@click.option("--railways", required=True, type=click.Path(exists=True))
@click.option("--output-edges", required=True, type=click.Path())
@click.option("--output-nodes", required=True, type=click.Path())
def main(edges, nodes, scope_path, population, airports, maritime, iww, railways,
         output_edges, output_nodes):
    graph, table = read_graph(edges)
    from_code = graph.codes(table.from_ref.to_numpy())
    to_code = graph.codes(table.to_ref.to_numpy())

    # 1-2. Main roads and the island full networks.
    main_rows = table.tag_highway.isin(MAIN_CLASSES).to_numpy()
    island = full_network_refs(nodes, scope_path)
    island_rows = np.isin(table.from_ref.to_numpy(), island) & np.isin(
        table.to_ref.to_numpy(), island
    )
    selected = main_rows | island_rows
    sources = np.unique(np.concatenate([from_code[selected], to_code[selected]]))
    print(
        f"{main_rows.sum():,} main-road edges; {island_rows.sum():,} island full-network "
        f"edges; {selected.sum():,} together",
        flush=True,
    )

    # 3. Each point of interest to its nearest road node, then along the
    # shortest path to the selected network.
    points = read_points(population, airports, maritime, iww, railways)
    node_table = pq.read_table(nodes, columns=["id", "geometry"])
    x, y = point_coordinates(node_table["geometry"])
    position, distance = NearestLonLat(x, y).query(points.geometry.x.values, points.geometry.y.values)
    targets = graph.codes(node_refs(node_table["id"].take(position)))
    targets = targets[targets >= 0]
    del node_table, x, y
    _, predecessors = graph.search(sources)
    reached = (predecessors[targets] >= 0) | np.isin(targets, sources)
    path_rows = graph.tree_rows(predecessors, targets[reached])

    # Points whose road component has no main road: take the whole component.
    labels = graph.components()
    lone = np.setdiff1d(np.unique(labels[targets[~reached]]), np.unique(labels[sources]))
    component_rows = np.flatnonzero(np.isin(labels[from_code], lone))
    rows = np.union1d(np.flatnonzero(selected), np.union1d(path_rows, component_rows))
    print(
        f"{len(points):,} points of interest (median {np.median(distance):,.0f} m to a road "
        f"node): {len(path_rows):,} path edges; {(~reached).sum():,} points in "
        f"{len(lone):,} components without a main road ({len(component_rows):,} edges)",
        flush=True,
    )
    print(points.groupby("kind").size().to_string(), flush=True)

    selected_edges = read_rows(edges, rows)
    ends = pd.unique(np.concatenate([selected_edges.from_id, selected_edges.to_id]))
    selected_nodes = read_nodes(nodes, ids=ends)
    if len(selected_nodes) != len(ends):
        raise click.ClickException("Selected edges have endpoints missing from the nodes")
    selected_edges.to_parquet(output_edges, index=False)
    selected_nodes.to_parquet(output_nodes, index=False)
    print(f"Selected {len(selected_edges):,} edges and {len(selected_nodes):,} nodes")


if __name__ == "__main__":
    main()
