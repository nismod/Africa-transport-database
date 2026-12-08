"""Route the named road corridors and add the routes to the road network.

Waypoint pairs come from every corridor workbook (``--workbook``, repeatable:
road_corridors.xlsx and the per-corridor Lobito, MDG, NS, TA and TSH
workbooks), less the authored exclusions. Each end snaps to the nearest
topology node in its own country. Each pair is routed on the full road
topology (all classes), with lower classes penalised
(aftdb.corridors.CLASS_PENALTY) so a route follows the main road where one
exists. Routed edges not yet in the network are added to it; every routed
edge gets the names of the corridors using it (``corridor_name``, "/"-joined).

``--output-review`` writes a GeoPackage for checking the routes: layer
``after_class_penalty`` has every leg's route as routed; layer
``before_plain_length`` has the legs of the supplementary workbooks (all but
road_corridors.xlsx) routed by plain length, as they were before the class
penalty applied to them; layer ``waypoints`` has the leg ends as given and as
snapped. Both route layers carry ``overlap_pct``: the share of the route's
length on edges the other route also uses.
"""

import json
from pathlib import Path

import click
import geopandas as gpd
import numpy as np
import pandas as pd
from pyproj import Geod

from aftdb.boundaries import BoundaryIndex, assign_iso3, read_boundaries
from aftdb.corridors import exclude_rows, routing_cost
from aftdb.geo import NearestLonLat
from aftdb.roadgraph import node_refs, read_graph, read_nodes, read_rows
from shapely.geometry import LineString, Point
from shapely.ops import linemerge

GEOD = Geod(ellps="WGS84")
PRIMARY_WORKBOOK = "road_corridors.xlsx"


def route_all(graph, legs, codes, lengths, limits, positions):
    """Route the legs at ``positions``; an empty array where none is accepted."""
    routes = {}
    starts = pd.Series(positions, index=positions).groupby(codes["start"][positions])
    for source, group in starts:
        if source < 0:
            continue
        chosen = group.to_numpy()
        paths = graph.route(source, codes["end"][chosen], limit=limits[chosen].max())
        for position, path in zip(chosen, paths):
            if lengths[path].sum() <= limits[position]:
                routes[position] = path
    return [routes.get(p, np.array([], dtype=np.int64)) for p in positions]


def review_layers(legs, routes, plain, plain_positions, lengths, geometry, waypoints):
    """The route review layers (see the module docstring)."""
    def line(rows):
        return linemerge(list(geometry.loc[rows])) if len(rows) else None

    def overlap(rows, other):
        if not len(rows) or not len(other):
            return None
        shared = np.isin(rows, other)
        return round(100 * lengths[rows][shared].sum() / lengths[rows].sum(), 1)

    columns = ["workbook", "workbook_row", "corridor_name", "start_location", "end_location",
               "source_id", "target_id"]
    plain_by_position = dict(zip(plain_positions, plain))
    after = legs[columns].copy()
    after["routing"] = "class penalty"
    after["route_km"] = [round(lengths[r].sum() / 1000, 2) for r in routes]
    after["overlap_pct"] = [
        overlap(r, plain_by_position[p]) if p in plain_by_position else None
        for p, r in enumerate(routes)
    ]
    after = gpd.GeoDataFrame(after, geometry=[line(r) for r in routes], crs=4326)
    before = legs.loc[plain_positions, columns].copy()
    before["routing"] = "plain length"
    before["route_km"] = [round(lengths[r].sum() / 1000, 2) for r in plain]
    before["overlap_pct"] = [overlap(r, routes[p]) for p, r in zip(plain_positions, plain)]
    before = gpd.GeoDataFrame(before, geometry=[line(r) for r in plain], crs=4326)
    return {"after_class_penalty": after, "before_plain_length": before, "waypoints": waypoints}


def read_waypoints(workbooks, exclusions):
    frames = []
    for workbook in workbooks:
        name = Path(workbook).name
        frame = exclude_rows(pd.read_excel(workbook), exclusions, name)
        frame["workbook"] = name
        frame["workbook_row"] = frame.index + 2
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


@click.command()
@click.option("--road-edges", required=True, type=click.Path(exists=True))
@click.option("--road-nodes", required=True, type=click.Path(exists=True))
@click.option("--topology-edges", required=True, type=click.Path(exists=True))
@click.option("--topology-nodes", required=True, type=click.Path(exists=True))
@click.option("--workbook", "workbooks", required=True, multiple=True, type=click.Path(exists=True))
@click.option("--boundaries", required=True, type=click.Path(exists=True))
@click.option("--authored-edits", required=True, type=click.Path(exists=True))
@click.option("--output-edges", required=True, type=click.Path())
@click.option("--output-nodes", required=True, type=click.Path())
@click.option("--output-legs", required=True, type=click.Path())
@click.option("--output-review", type=click.Path(), help="Route review GeoPackage")
def main(road_edges, road_nodes, topology_edges, topology_nodes, workbooks, boundaries,
         authored_edits, output_edges, output_nodes, output_legs, output_review):
    authored = json.loads(Path(authored_edits).read_text(encoding="utf8"))
    legs = read_waypoints(workbooks, authored.get("road_corridor_exclusions", []))
    country_index = BoundaryIndex(read_boundaries(boundaries))
    ends = {}
    for end in ("start", "end"):
        ends[end] = gpd.GeoSeries(
            gpd.points_from_xy(legs[f"{end}_longitude"], legs[f"{end}_latitude"]), crs=4326
        )
        legs[f"{end}_iso3"] = assign_iso3(ends[end], country_index).iso3.to_numpy()

    graph, table = read_graph(topology_edges, cost=routing_cost)
    lengths = table.length_m.to_numpy()
    print(f"Routing graph: {graph.n:,} nodes, {len(table):,} edges", flush=True)

    # Snap each end to the nearest topology node in its country.
    countries = sorted(set(legs.start_iso3) | set(legs.end_iso3))
    nodes = read_nodes(topology_nodes, iso3=countries)
    codes = {}
    for end in ("start", "end"):
        code = np.full(len(legs), -1)
        for iso3, rows in legs.groupby(f"{end}_iso3").groups.items():
            candidates = nodes[nodes.iso_a3 == iso3]
            if candidates.empty:
                print(f"No road nodes in {iso3}: {len(rows)} {end} waypoints not snapped")
                continue
            position, _ = NearestLonLat(candidates.geometry.x, candidates.geometry.y).query(
                ends[end].x.values[rows], ends[end].y.values[rows]
            )
            code[rows] = graph.codes(node_refs(candidates.id.to_numpy()[position]))
        codes[end] = code
        legs[f"{'source' if end == 'start' else 'target'}_id"] = np.where(
            code >= 0, "road_n" + pd.Series(graph.refs[np.maximum(code, 0)]).astype(str), None
        )

    # Accept a route no longer than four times the straight-line distance (plus
    # 20 km for short legs). One search per source serves all its legs, out to
    # the largest of their limits in penalised metres.
    _, _, straight = GEOD.inv(ends["start"].x.values, ends["start"].y.values,
                              ends["end"].x.values, ends["end"].y.values)
    limits = 4 * straight + 20_000
    routes = route_all(graph, legs, codes, lengths, limits, np.arange(len(legs)))
    plain_positions = np.flatnonzero(legs.workbook.to_numpy() != PRIMARY_WORKBOOK)
    plain = []
    if output_review:
        plain = route_all(graph.reweighted(lengths), legs, codes, lengths, limits, plain_positions)
    del graph

    selected_edges = gpd.read_parquet(road_edges)
    selected_ids = set(selected_edges.id)
    route_rows = np.unique(np.concatenate(routes)) if len(routes) else np.array([], int)
    routed = read_rows(topology_edges, route_rows)
    row_ids = pd.Series(routed.id.to_numpy(), index=route_rows)
    names = {}
    legs["routed"] = [len(r) > 0 for r in routes]
    legs["route_km"] = [round(lengths[r].sum() / 1000, 2) for r in routes]
    legs["added_km"] = [
        round(lengths[r][~row_ids.loc[r].isin(selected_ids).to_numpy()].sum() / 1000, 2)
        if len(r) else 0.0
        for r in routes
    ]
    for name, rows in zip(legs.corridor_name, routes):
        for edge in row_ids.loc[rows]:
            names.setdefault(edge, set()).add(name)

    additions = routed[~routed.id.isin(selected_ids)]
    edges = gpd.GeoDataFrame(
        pd.concat([selected_edges, additions.reindex(columns=selected_edges.columns)],
                  ignore_index=True),
        geometry="geometry", crs=selected_edges.crs,
    )
    edges["corridor_name"] = edges.id.map(
        pd.Series({edge: "/".join(sorted(n)) for edge, n in names.items()}, dtype=object)
    )
    road_nodes = gpd.read_parquet(road_nodes)
    ends_needed = set(additions.from_id) | set(additions.to_id)
    added_nodes = read_nodes(topology_nodes, ids=ends_needed - set(road_nodes.id))
    road_nodes = gpd.GeoDataFrame(
        pd.concat([road_nodes, added_nodes], ignore_index=True),
        geometry="geometry", crs=road_nodes.crs,
    )
    edges.to_parquet(output_edges, index=False)
    road_nodes.to_parquet(output_nodes, index=False)
    columns = ["workbook", "workbook_row", "corridor_name", "start_location", "end_location",
               "start_iso3", "end_iso3", "source_id", "target_id", "routed", "route_km",
               "added_km"]
    legs[columns].to_csv(output_legs, index=False)
    if output_review:
        review_rows = np.unique(np.concatenate([route_rows, *plain])) if len(plain) else route_rows
        geometry = read_rows(topology_edges, review_rows, columns=["id", "geometry"]).geometry
        geometry.index = review_rows
        node_points = nodes.set_index("id").geometry
        waypoints = []
        for end, node in (("start", "source_id"), ("end", "target_id")):
            for position, row in legs.iterrows():
                given = Point(row[f"{end}_longitude"], row[f"{end}_latitude"])
                snapped = node_points.get(row[node]) if row[node] else None
                waypoints.append({
                    "workbook": row.workbook, "workbook_row": row.workbook_row,
                    "corridor_name": row.corridor_name, "end": end,
                    "location": row[f"{end}_location"], "node_id": row[node],
                    "geometry": LineString([given, snapped]) if snapped is not None else None,
                })
        waypoints = gpd.GeoDataFrame(waypoints, geometry="geometry", crs=4326)
        layers = review_layers(legs, routes, plain, plain_positions, lengths, geometry, waypoints)
        for layer, frame in layers.items():
            frame.to_file(output_review, layer=layer, driver="GPKG")
        print(layers["before_plain_length"].drop(columns="geometry").to_string())
    print(
        f"{legs.routed.sum()}/{len(legs)} legs routed; {len(additions):,} edges "
        f"({additions.length_m.sum() / 1000:,.0f} km) added"
    )
    unrouted = legs[~legs.routed]
    if len(unrouted):
        print(unrouted[["workbook", "workbook_row", "corridor_name", "start_location",
                        "end_location"]].to_string())


if __name__ == "__main__":
    main()
