"""Corridor waypoint routing on the full OSM road topology.

Primary corridor legs are routed on the published (selected) road network plus
the full topology of each leg's end countries, then the routed edges are merged
into the published network. Lower road classes are penalised so a corridor
follows the main road where one exists, and uses tertiary/unclassified roads
only where the main road is missing (e.g. Madagascar RN12a, reclassified to
tertiary in OSM in 2026).
"""

import geopandas as gpd
import numpy as np
import pandas as pd
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

# Cost multiplier on length by OSM class (link variants share their parent's).
CLASS_PENALTY = {
    "motorway": 1.0,
    "trunk": 1.0,
    "primary": 1.0,
    "secondary": 1.0,
    "tertiary": 1.2,
    "unclassified": 1.5,
    "residential": 2.0,
    "living_street": 2.0,
    "service": 3.0,
    "track": 3.0,
}
DEFAULT_PENALTY = 3.0


def exclude_rows(waypoints, exclusions, workbook):
    """Drop authored waypoint-row exclusions, checking each row still matches."""
    drop = []
    for exclusion in exclusions:
        if exclusion["workbook"] != workbook:
            continue
        index = exclusion["row"] - 2
        if index not in waypoints.index:
            raise ValueError(f"Corridor exclusion guard: no row {exclusion['row']}")
        row = waypoints.loc[index]
        for column in ("corridor_name", "start_location", "end_location"):
            if str(row[column]) != exclusion[column]:
                raise ValueError(
                    f"Corridor exclusion guard: {workbook} row {exclusion['row']} "
                    f"{column} is {row[column]!r}, expected {exclusion[column]!r}"
                )
        drop.append(index)
    return waypoints.drop(index=drop)


def routing_cost(edges):
    penalty = edges.tag_highway.map(CLASS_PENALTY).fillna(DEFAULT_PENALTY)
    return edges.length_m * penalty


def route_legs(graph_edges, legs, limits=None):
    """Shortest paths (by ``cost``) for ``legs`` (source, target) node-ID pairs.

    ``graph_edges`` needs ``id``, ``from_id``, ``to_id`` and ``cost``. Searches
    run with scipy's Dijkstra on integer vertex codes and stop at ``limits``
    (cost units, one per leg; default unlimited), which keeps continent-scale
    topologies fast. Returns a list of edge-ID lists, empty where no path
    exists within the limit.
    """
    codes, names = pd.factorize(
        pd.concat([graph_edges.from_id, graph_edges.to_id], ignore_index=True)
    )
    count = len(graph_edges)
    n = len(names)
    u, v = codes[:count], codes[count:]
    low, high = np.minimum(u, v), np.maximum(u, v)
    # Parallel edges: keep the cheapest for each vertex pair.
    frame = pd.DataFrame(
        {"key": low.astype("int64") * n + high, "cost": graph_edges.cost.to_numpy(),
         "id": graph_edges.id.to_numpy(), "low": low, "high": high}
    )
    frame = frame[frame.low != frame.high].sort_values("cost").drop_duplicates("key")
    matrix = csr_matrix(
        (frame.cost.to_numpy() + 1e-6, (frame.low.to_numpy(), frame.high.to_numpy())),
        shape=(n, n),
    )
    # Symmetrise once: dijkstra(directed=False) rebuilds the symmetric matrix
    # on every call, which dominates on continent-scale graphs.
    matrix = (matrix + matrix.T).tocsr()
    edge_of = pd.Series(frame.id.to_numpy(), index=frame.key.to_numpy())
    vertex = pd.Series(np.arange(n), index=names)
    if limits is None:
        limits = [np.inf] * len(legs)

    by_source = {}
    for (source, target), limit in zip(legs, limits):
        if source in vertex.index and target in vertex.index and source != target:
            entry = by_source.setdefault(source, [set(), 0.0])
            entry[0].add(target)
            entry[1] = max(entry[1], limit)
    found = {}
    for source, (targets, limit) in by_source.items():
        origin = int(vertex[source])
        _, predecessors = dijkstra(
            matrix, directed=True, indices=origin, limit=limit,
            return_predecessors=True,
        )
        for target in targets:
            node = int(vertex[target])
            if predecessors[node] < 0:
                continue
            path = []
            while node != origin:
                previous = int(predecessors[node])
                a, b = min(node, previous), max(node, previous)
                path.append(edge_of[a * n + b])
                node = previous
            found[(source, target)] = path[::-1]
    return [found.get((source, target), []) for source, target in legs]


def snap_waypoints(points, nodes):
    """Nearest node ID for each waypoint, in the order of ``points``."""
    joined = gpd.sjoin_nearest(
        points.to_crs(3395), nodes[["id", "geometry"]].to_crs(3395), how="left"
    ).reset_index()
    joined = (
        joined.sort_values(["index", "id"])
        .drop_duplicates("index")
        .sort_values("index")
    )
    return joined.id.to_numpy()


def country_of(points, boundaries):
    joined = gpd.sjoin_nearest(
        points.to_crs(3395), boundaries[["ADM0_A3", "geometry"]].to_crs(3395)
    ).reset_index()
    return (
        joined.sort_values("index").drop_duplicates("index").ADM0_A3.to_numpy()
    )


def read_country(cache, iso3):
    edges = gpd.read_parquet(cache / iso3 / "edges.parquet")
    nodes = gpd.read_parquet(cache / iso3 / "nodes.parquet")
    return edges, nodes


def concat(frames):
    frames = [f for f in frames if len(f)]
    return gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=frames[0].crs)
