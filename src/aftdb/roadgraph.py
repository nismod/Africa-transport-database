"""The continent-wide road topology as one scipy graph, and row-level reads.

The topology (``data/road_topology/{edges,nodes}.parquet``, from
tools/road_topology) is one GeoParquet table per layer, sorted by country.
Steps that route over it (POI connections, facility access, corridors) build
one ``RoadGraph`` from a few columns of the whole edge table, search it with
scipy's Dijkstra, and read back only the edges a result uses, by their row
position in the file (``read_rows``).

Node IDs are ``road_n<OSM node ID>``; the graph works on the integer OSM IDs.
"""

import json

import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components, dijkstra

from aftdb.ids import ROAD_NODE

# Main classes: the published (core) network starts from these. Link roads
# carry their parent class in the topology.
MAIN_CLASSES = ["motorway", "trunk", "primary", "secondary", "tertiary"]


def node_refs(ids):
    """OSM node IDs (int64) from ``road_n<id>`` strings (Arrow or array-like)."""
    if not isinstance(ids, (pa.Array, pa.ChunkedArray)):
        ids = pa.array(np.asarray(ids, dtype=object), pa.string())
    return (
        pc.cast(pc.utf8_slice_codeunits(ids, len(ROAD_NODE)), pa.int64())
        .to_numpy()
        .astype(np.int64)
    )


def node_ids(refs):
    """``road_n<id>`` strings for OSM node IDs."""
    return ROAD_NODE + pd.Series(np.asarray(refs)).astype(str).to_numpy().astype(object)


def point_coordinates(wkb):
    """(x, y) arrays from an Arrow array of WKB points."""
    import shapely

    xy = shapely.get_coordinates(shapely.from_wkb(np.asarray(wkb.to_numpy(zero_copy_only=False))))
    return xy[:, 0], xy[:, 1]


class RoadGraph:
    """Undirected graph over the topology edges, for scipy Dijkstra.

    ``from_refs``/``to_refs`` are the OSM node IDs at each edge's ends,
    ``weight`` its cost and ``rows`` its row position in the edge file.
    Parallel edges keep the cheapest. Vertices are numbered by sorted OSM ID.
    """

    def __init__(self, from_refs, to_refs, weight, rows):
        count = len(from_refs)
        self.refs, inverse = np.unique(
            np.concatenate([from_refs, to_refs]), return_inverse=True
        )
        self.n = n = len(self.refs)
        u, v = inverse[:count], inverse[count:]
        low, high = np.minimum(u, v), np.maximum(u, v)
        keep = low != high
        low, high = low[keep], high[keep]
        weight, rows = np.asarray(weight, dtype=float)[keep], np.asarray(rows)[keep]
        key = low.astype(np.int64) * n + high
        order = np.lexsort((weight, key))
        first = np.ones(len(order), dtype=bool)
        first[1:] = key[order][1:] != key[order][:-1]
        order = order[first]
        self.keys = key[order]
        self.key_rows = rows[order]
        matrix = csr_matrix(
            (weight[order] + 1e-6, (low[order], high[order])), shape=(n, n)
        )
        # Symmetrise once: dijkstra(directed=False) would on every call.
        self.matrix = (matrix + matrix.T).tocsr()

    def reweighted(self, weight_by_row):
        """The same graph with each kept edge weighted by ``weight_by_row[row]``.

        Parallel edges stay the ones chosen by the original weights.
        """
        low, high = np.divmod(self.keys, self.n)
        weight = np.asarray(weight_by_row, dtype=float)[self.key_rows]
        matrix = csr_matrix((weight + 1e-6, (low, high)), shape=(self.n, self.n))
        graph = object.__new__(RoadGraph)
        graph.__dict__.update(self.__dict__)
        graph.matrix = (matrix + matrix.T).tocsr()
        return graph

    def codes(self, refs):
        """Vertex codes for OSM node IDs; -1 where a node is not in the graph."""
        refs = np.asarray(refs, dtype=np.int64)
        position = np.searchsorted(self.refs, refs)
        position = np.minimum(position, self.n - 1)
        return np.where(self.refs[position] == refs, position, -1)

    def edge_rows(self, a, b):
        """Edge-file rows of the edges joining vertex codes ``a`` and ``b``."""
        a, b = np.asarray(a), np.asarray(b)
        key = np.minimum(a, b).astype(np.int64) * self.n + np.maximum(a, b)
        return self.key_rows[np.searchsorted(self.keys, key)]

    def search(self, sources, limit=np.inf):
        """Distance and predecessor of every vertex from the nearest source."""
        sources = np.unique(np.asarray(sources))
        sources = sources[sources >= 0]
        if len(sources) == 0:
            return np.full(self.n, np.inf), np.full(self.n, -9999)
        distance, predecessors, _ = dijkstra(
            self.matrix,
            directed=True,
            indices=sources,
            limit=limit,
            min_only=True,
            return_predecessors=True,
        )
        return distance, predecessors

    def tree_rows(self, predecessors, targets):
        """Edge rows on the search-tree paths from ``targets`` to their source.

        Paths share their common part, so each tree edge is walked once.
        Unreached targets contribute nothing.
        """
        seen = np.zeros(self.n, dtype=bool)
        a, b = [], []
        for code in np.unique(np.asarray(targets)):
            code = int(code)
            while code >= 0 and not seen[code] and predecessors[code] >= 0:
                seen[code] = True
                previous = int(predecessors[code])
                a.append(code)
                b.append(previous)
                code = previous
        if not a:
            return np.array([], dtype=np.int64)
        return np.unique(self.edge_rows(a, b))

    def path_rows(self, predecessors, target):
        """Edge rows from vertex ``target`` back to its search source."""
        a, b = [], []
        code = int(target)
        while code >= 0 and predecessors[code] >= 0:
            previous = int(predecessors[code])
            a.append(code)
            b.append(previous)
            code = previous
        return self.edge_rows(a, b) if a else np.array([], dtype=np.int64)

    def route(self, source, targets, limit=np.inf):
        """Edge rows along the shortest path from ``source`` to each target,
        in order from the source; an empty array where none is found."""
        _, predecessors = dijkstra(
            self.matrix, directed=True, indices=int(source), limit=limit,
            return_predecessors=True,
        )
        paths = []
        for target in targets:
            code = int(target)
            if code < 0 or (predecessors[code] < 0 and code != source):
                paths.append(np.array([], dtype=np.int64))
                continue
            a, b = [], []
            while code != source:
                previous = int(predecessors[code])
                a.append(code)
                b.append(previous)
                code = previous
            paths.append(self.edge_rows(a[::-1], b[::-1]) if a else np.array([], dtype=np.int64))
        return paths

    def components(self):
        """Connected-component label of every vertex."""
        _, labels = connected_components(self.matrix, directed=False)
        return labels


def read_graph(edges_path, cost=None, columns=("tag_highway",)):
    """A ``RoadGraph`` of the whole edge file and the columns it was built from.

    ``cost`` maps the edge table (a DataFrame with ``length_m`` and
    ``columns``) to weights; the default is ``length_m``. Returns the graph
    and that DataFrame (one row per file row, with ``from_ref``/``to_ref``).
    """
    table = pq.read_table(edges_path, columns=["from_id", "to_id", "length_m", *columns])
    frame = pd.DataFrame(
        {
            "from_ref": node_refs(table["from_id"]),
            "to_ref": node_refs(table["to_id"]),
            "length_m": table["length_m"].to_numpy(),
            **{c: table[c].to_numpy(zero_copy_only=False) for c in columns},
        }
    )
    del table
    weight = frame.length_m.to_numpy() if cost is None else np.asarray(cost(frame))
    graph = RoadGraph(
        frame.from_ref.to_numpy(), frame.to_ref.to_numpy(), weight, np.arange(len(frame))
    )
    return graph, frame


def to_geodataframe(table, path):
    geo = json.loads(pq.read_schema(path).metadata[b"geo"])
    column = geo["primary_column"]
    crs = geo["columns"][column].get("crs", "EPSG:4326")
    frame = table.drop([column]).to_pandas()
    frame[column] = gpd.GeoSeries.from_wkb(table[column].to_numpy(zero_copy_only=False))
    return gpd.GeoDataFrame(frame, geometry=column, crs=crs or "EPSG:4326")


def read_rows(path, rows, columns=None):
    """The rows at positions ``rows`` of a GeoParquet file, in file order."""
    rows = np.unique(np.asarray(rows, dtype=np.int64))
    source = pq.ParquetFile(path)
    sizes = [source.metadata.row_group(i).num_rows for i in range(source.num_row_groups)]
    starts = np.concatenate([[0], np.cumsum(sizes)])
    parts = []
    for group in range(source.num_row_groups):
        lo, hi = np.searchsorted(rows, [starts[group], starts[group + 1]])
        if hi > lo:
            part = source.read_row_group(group, columns=columns)
            parts.append(part.take(pa.array(rows[lo:hi] - starts[group])))
    if parts:
        table = pa.concat_tables(parts)
    else:
        table = source.schema_arrow.empty_table()
        if columns:
            table = table.select(columns)
    return to_geodataframe(table, path)


def read_nodes(path, ids=None, iso3=None):
    """Topology nodes, all or those with ``ids`` (and/or in countries ``iso3``)."""
    filters = [("iso_a3", "in", list(iso3))] if iso3 is not None else None
    table = pq.read_table(path, filters=filters)
    if ids is not None:
        value_set = pa.array(np.asarray(list(ids), dtype=object), pa.string())
        table = table.filter(pc.is_in(table["id"], value_set=value_set))
    return to_geodataframe(table, path)


def read_edges(path, filters=None, columns=None):
    """Topology edges, optionally filtered (e.g. by country), as a GeoDataFrame."""
    return to_geodataframe(pq.read_table(path, filters=filters, columns=columns), path)
