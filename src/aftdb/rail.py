"""Rail network repairs: authored edits, end-to-edge joins and gap reporting.

Distances are geodesic (WGS84). Geometries are expected in EPSG:4326 with
integer ``oid`` node/edge IDs and ``source``/``target`` edge endpoints, as built
in ``scripts/preprocess/rail_data_cleaning.py`` before IDs are prefixed.
"""

import math

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from pyproj import Geod
from shapely.geometry import LineString, Point
from shapely.ops import substring

GEOD = Geod(ellps="WGS84")
METRES_PER_DEGREE = 111_320.0


def geodesic_distance(a, b):
    """Geodesic distance in metres between two shapely points."""
    return GEOD.inv(a.x, a.y, b.x, b.y)[2]


def geodesic_length(geometry):
    return GEOD.geometry_length(geometry)


def search_radius(point, metres):
    """A radius in degrees that covers ``metres`` around ``point`` in any direction."""
    scale = max(math.cos(math.radians(point.y)), 0.01)
    return 1.05 * metres / (METRES_PER_DEGREE * scale)


class UnionFind:
    def __init__(self):
        self.parent = {}

    def find(self, item):
        self.parent.setdefault(item, item)
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[item] != root:
            self.parent[item], item = root, self.parent[item]
        return root

    def union(self, a, b):
        self.parent[self.find(a)] = self.find(b)


def delete_base_edges(edges, deletions):
    """Remove authored base-edge deletions, checking each guard first."""
    remove = set()
    for deletion in deletions:
        ids = set(deletion["ids"])
        selected = edges[edges.oid.isin(ids)]
        if len(selected) != len(ids):
            missing = sorted(ids - set(selected.oid))[:5]
            raise ValueError(
                f"Base edge deletion guard: {deletion['line']} IDs missing, e.g. {missing}"
            )
        if set(selected.line) != {deletion["line"]}:
            raise ValueError(
                f"Base edge deletion guard: {deletion['line']} IDs carry lines "
                f"{sorted(set(selected.line))}"
            )
        expected = deletion["expected_length"]
        if abs(selected["length"].sum() - expected) > 0.01 * expected:
            raise ValueError(
                f"Base edge deletion guard: {deletion['line']} length "
                f"{selected['length'].sum():.1f} != {expected}"
            )
        remove |= ids
    print(f"* Deleted {len(remove)} authored base rail edges")
    return edges[~edges.oid.isin(remove)].copy()


def clip_to_base(lines, base_edges, metres):
    """Drop the parts of ``lines`` lying within ``metres`` of ``base_edges``."""
    crs = lines.crs
    projected = lines.to_crs(epsg=3395)
    near = base_edges.to_crs(epsg=3395)
    near = near[near.intersects(projected.union_all().buffer(10 * metres))]
    # Mercator stretches distances by 1/cos(latitude); widen the buffer to match.
    latitude = abs(lines.union_all().centroid.y)
    buffer = near.buffer(metres / math.cos(math.radians(latitude))).union_all()
    projected["geometry"] = projected.geometry.difference(buffer)
    clipped = projected.explode(index_parts=False)
    clipped = clipped[~clipped.geometry.is_empty & (clipped.geometry.length > 10)]
    return clipped.to_crs(crs).reset_index(drop=True)


def set_line_status(edges, edits):
    """Apply guarded line-level status edits."""
    edges = edges.copy()
    for edit in edits:
        selected = edges.line == edit["line"]
        if not selected.any():
            raise ValueError(f"Status edit guard: no rail line {edit['line']!r}")
        actual = set(edges.loc[selected, "status"])
        if not actual <= set(edit["expected"]):
            raise ValueError(
                f"Status edit guard: {edit['line']!r} has status {sorted(actual)}"
            )
        edges.loc[selected, "status"] = edit["value"]
        print(f"* Set {selected.sum()} edges of {edit['line']} to {edit['value']}")
    return edges


class RailGraph:
    """Mutable edge/node tables that support splitting edges at a point."""

    attributes = ("country", "line", "status", "mode", "gauge")

    def __init__(self, edges, nodes):
        self.edges = edges.reset_index(drop=True).copy()
        self.nodes = nodes.reset_index(drop=True).copy()
        self.next_edge = int(self.edges.oid.max()) + 1
        self.next_node = int(self.nodes.oid.max()) + 1
        self.new_edges = []
        self.new_nodes = []
        self.removed = set()
        self.node_points = dict(zip(self.nodes.oid, self.nodes.geometry))
        self.components = UnionFind()
        for row in self.edges.itertuples():
            self.components.union(row.source, row.target)
        self.degree = pd.concat([self.edges.source, self.edges.target]).value_counts()
        self._rebuild()

    def _rebuild(self):
        frame = self.current_edges()
        self.index = frame.oid.to_numpy()
        self.geometries = frame.geometry.to_numpy()
        self.sources = frame.source.to_numpy()
        self.targets = frame.target.to_numpy()
        self.records = frame
        self.tree = shapely.STRtree(self.geometries)

    def current_edges(self):
        frames = [self.edges[~self.edges.oid.isin(self.removed)]]
        if self.new_edges:
            frames.append(pd.DataFrame(self.new_edges))
        frame = pd.concat(frames, ignore_index=True)
        frame = frame[~frame.oid.isin(self.removed)]
        return gpd.GeoDataFrame(frame, geometry="geometry", crs=self.edges.crs)

    def current_nodes(self):
        frames = [self.nodes]
        if self.new_nodes:
            frames.append(pd.DataFrame(self.new_nodes))
        return gpd.GeoDataFrame(
            pd.concat(frames, ignore_index=True), geometry="geometry", crs=self.nodes.crs
        )

    def add_edge(self, record, source, target, geometry):
        record = dict(record)
        record.update(
            oid=self.next_edge, source=source, target=target, geometry=geometry
        )
        self.next_edge += 1
        self.new_edges.append(record)
        self.components.union(source, target)
        for node in (source, target):
            self.degree[node] = self.degree.get(node, 0) + 1
        return record["oid"]

    def add_node(self, point, record=None):
        oid = self.next_node
        self.next_node += 1
        node = {"oid": oid, "geometry": point}
        if record:
            node.update(record)
        self.new_nodes.append(node)
        self.node_points[oid] = point
        return oid

    def nearest_edge(self, point, metres, exclude_component=None):
        """The closest edge within ``metres`` (geodesic), optionally in another component."""
        candidates = self.tree.query(point.buffer(search_radius(point, metres)))
        best = None
        for i in candidates:
            if self.index[i] in self.removed:
                continue
            if (
                exclude_component is not None
                and self.components.find(self.sources[i]) == exclude_component
            ):
                continue
            line = self.geometries[i]
            projected = line.interpolate(line.project(point))
            distance = geodesic_distance(point, projected)
            if distance <= metres and (best is None or distance < best[0]):
                best = (distance, i, projected)
        return best

    def attach(self, i, point, snap_metres=1.0):
        """Return a node on edge ``i`` at ``point``, splitting the edge if needed."""
        line = self.geometries[i]
        for node in (self.sources[i], self.targets[i]):
            if geodesic_distance(point, self.node_points[node]) <= snap_metres:
                return node
        record = self.records.iloc[i].to_dict()
        position = line.project(point)
        first = substring(line, 0, position)
        second = substring(line, position, line.length)
        node = self.add_node(Point(point.x, point.y))
        self.removed.add(self.index[i])
        for node_id in (self.sources[i], self.targets[i]):
            self.degree[node_id] -= 1
        first = LineString(list(first.coords[:-1]) + [(point.x, point.y)])
        second = LineString([(point.x, point.y)] + list(second.coords[1:]))
        self.add_edge(record, self.sources[i], node, first)
        self.add_edge(record, node, self.targets[i], second)
        self._rebuild()
        return node

    def incident_record(self, node):
        frame = self.records
        rows = frame[(frame.source == node) | (frame.target == node)]
        return {key: rows.iloc[0][key] for key in self.attributes if key in rows}

    def connect(self, node, target, kind, line=None):
        record = self.incident_record(node)
        if line is not None:
            record["line"] = line
        geometry = LineString([self.node_points[node], self.node_points[target]])
        self.add_edge(record, node, target, geometry)
        self._rebuild()
        return {
            "kind": kind,
            "from_node": node,
            "to_node": target,
            "line": record.get("line"),
            "length_m": round(geodesic_length(geometry), 2),
            "lon": self.node_points[node].x,
            "lat": self.node_points[node].y,
        }


def join_dangling_ends(graph, candidate_nodes, metres):
    """Join degree-1 ``candidate_nodes`` to the nearest edge of another component.

    The nearest edge is split at the closest point and a straight connector is
    added, so T-junctions mid-span are closed (component joins elsewhere only
    consider node-to-node distances).
    """
    joins = []
    for node in sorted(candidate_nodes):
        if graph.degree.get(node, 0) != 1:
            continue
        point = graph.node_points[node]
        component = graph.components.find(node)
        found = graph.nearest_edge(point, metres, exclude_component=component)
        if found is None:
            continue
        distance, i, projected = found
        line = graph.records.iloc[i].line
        target = graph.attach(i, projected)
        if target == node:
            continue
        joins.append(
            graph.connect(node, target, "end-to-edge join") | {"joined_line": line}
        )
    print(f"* Joined {len(joins)} rail line ends to nearby edges within {metres} m")
    return joins


def add_authored_connectors(graph, connectors, snap_metres=1.0):
    joins = []
    for connector in connectors:
        ends = []
        for coordinates in (connector["from"], connector["to"]):
            point = Point(coordinates)
            found = graph.nearest_edge(point, snap_metres)
            if found is None:
                raise ValueError(
                    f"Authored rail connector end {coordinates} is not within "
                    f"{snap_metres} m of the rail network"
                )
            ends.append(graph.attach(found[1], found[2]))
        joins.append(
            graph.connect(*ends, "authored connector", line=connector.get("line"))
            | {"reason": connector.get("reason")}
        )
    return joins


def connectivity_gaps(graph, project_edges, watch_lines, metres=50_000):
    """Describe every component outside the giant one that holds project lines."""
    edges = graph.current_edges()
    components = edges.source.map(graph.components.find)
    lengths = edges.geometry.map(geodesic_length)
    size = lengths.groupby(components).sum()
    giant = size.idxmax()
    rows = []
    for component, group in edges.groupby(components):
        if component == giant:
            continue
        lines = sorted(set(group.line.dropna()))
        if not (set(group.oid) & project_edges or set(lines) & set(watch_lines)):
            continue
        ends = pd.concat([group.source, group.target]).value_counts()
        nodes = [n for n, count in ends.items() if graph.degree.get(n, 0) == 1]
        nodes = nodes or list(ends.index)
        best = None
        for node in nodes:
            found = graph.nearest_edge(
                graph.node_points[node], metres, exclude_component=component
            )
            if found and (best is None or found[0] < best[0]):
                best = (found[0], node, graph.records.iloc[found[1]])
        rows.append(
            {
                "lines": "; ".join(lines),
                "edges": len(group),
                "length_km": round(lengths[group.index].sum() / 1000, 2),
                "gap_m": round(best[0], 1) if best else np.nan,
                "gap_from_lon": graph.node_points[best[1]].x if best else np.nan,
                "gap_from_lat": graph.node_points[best[1]].y if best else np.nan,
                "nearest_line": best[2].line if best else None,
                "nearest_in_giant": bool(
                    best and graph.components.find(best[2].source) == giant
                ),
            }
        )
    frame = pd.DataFrame(rows)
    watch = pd.DataFrame(
        [
            {
                "line": line,
                "in_giant_component": bool(
                    (edges.line == line).any()
                    and (components[edges.line == line] == giant).all()
                ),
            }
            for line in watch_lines
        ]
    )
    return frame.sort_values("gap_m") if len(frame) else frame, watch
