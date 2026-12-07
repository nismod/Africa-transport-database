"""Anchor airports and ports on OSM areas and build their road access links.

For each airport, sea port and IWW facility:

1. Match an OSM area: airports to an ``aeroway=aerodrome`` (IATA tag, then
   containment, then nearest within 5 km); ports and IWW facilities to an OSM
   port area (containment, then nearest within 2 km).
2. Anchor. Airports move to the terminal in their aerodrome nearest a road
   (else the aerodrome), keeping ``source_lon``/``source_lat`` and recording
   ``anchor_source``. Ports keep their (maritime/IWW network) point.
3. Access. With an area: one link per access road (aftdb.access.access_roads)
   that crosses the area boundary, or failing any, per road within 250 m;
   and the full-topology path from each access node to the published road
   network is added to it (``access_for`` names the facility). Without an
   area, or if no access road reaches the published network: one link to the
   nearest published road node within 3 km of the anchor. Sea ports without
   an OSM area use the v3 authored access point when their current point
   still equals the recorded source point; otherwise they are listed in the
   port anchor review CSV.
"""

import json
from pathlib import Path

import click
import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import LineString, Point

from aftdb.access import (
    ACCESS_PATH_LIMIT_M,
    access_roads,
    airport_anchor,
    match_airports,
    match_areas,
    preferred_access,
)
from aftdb.boundaries import BoundaryIndex, add_iso_code, assign_iso3, read_boundaries
from aftdb.geo import GEOD, buffer_m, geodesic_distance
from aftdb.io import read_layer, write_layer
from aftdb.roadgraph import node_refs, read_edges, read_graph, read_nodes, read_rows

NEAREST_ROAD_M = 3000.0


def read_facilities(airports, maritime, iww):
    air = read_layer(airports, "nodes").to_crs(4326)
    sea = read_layer(maritime, "nodes").to_crs(4326)
    sea = sea[sea.infra == "port"]
    river = gpd.read_file(iww, layer="nodes").to_crs(4326)
    river = river[river.infra != "IWW route"]
    return air, sea, river


def recipe_anchors(ports, recipe, review_rows):
    """Apply v3 authored access points to ports whose source point is unchanged."""
    anchors = {}
    entries = recipe["ports"]
    sources = gpd.GeoDataFrame(
        entries,
        geometry=[Point(e["source"]) for e in entries],
        crs=4326,
    )
    used = set()
    for port in ports.itertuples():
        near = sources.iloc[
            sources.sindex.query(buffer_m(port.geometry, 50), predicate="intersects")
        ]
        for entry in near.itertuples():
            if geodesic_distance(port.geometry, entry.geometry) <= 1.0:
                anchors[port.id] = Point(entry.anchor)
                used.add(entry.Index)
                break
    for entry in sources.drop(index=list(used)).itertuples():
        # The recorded source point no longer matches: the port moved in the
        # source (or was dropped). List it, with the nearest current port.
        if len(ports):
            distance = ports.geometry.apply(lambda g: geodesic_distance(g, entry.geometry))
            nearest = ports.loc[distance.idxmin()]
            shift = distance.min()
        else:
            nearest, shift = None, np.nan
        review_rows.append(
            {
                "reason": "source point moved; v3 access point not applied",
                "v3_id": entry.v3_id,
                "v3_name": entry.name,
                "port_id": None if nearest is None else nearest.id,
                "port_name": None if nearest is None else nearest["name"],
                "source_lon": None if nearest is None else nearest.geometry.x,
                "source_lat": None if nearest is None else nearest.geometry.y,
                "recorded_source_lon": entry.source[0],
                "recorded_source_lat": entry.source[1],
                "v3_anchor_lon": entry.anchor[0],
                "v3_anchor_lat": entry.anchor[1],
                "shift_m": round(shift, 1),
            }
        )
    return anchors


@click.command()
@click.option("--airports", required=True, help="GeoPackage or {layer} GeoParquet template")
@click.option("--maritime", required=True, help="GeoPackage or {layer} GeoParquet template")
@click.option("--iww", required=True, type=click.Path(exists=True))
@click.option("--areas", required=True, type=click.Path(exists=True))
@click.option("--port-recipe", required=True, type=click.Path(exists=True))
@click.option("--road-edges", required=True, type=click.Path(exists=True))
@click.option("--road-nodes", required=True, type=click.Path(exists=True))
@click.option("--topology-edges", required=True, type=click.Path(exists=True))
@click.option("--topology-nodes", required=True, type=click.Path(exists=True))
@click.option("--boundaries", required=True, type=click.Path(exists=True))
@click.option("--output-airports", required=True, help="GeoPackage or {layer} GeoParquet template")
@click.option("--output-road-edges", required=True, type=click.Path())
@click.option("--output-road-nodes", required=True, type=click.Path())
@click.option("--output-links", required=True, type=click.Path())
@click.option("--output-anchors", required=True, type=click.Path())
@click.option("--output-port-review", required=True, type=click.Path())
def main(
    airports,
    maritime,
    iww,
    areas,
    port_recipe,
    road_edges,
    road_nodes,
    topology_edges,
    topology_nodes,
    boundaries,
    output_airports,
    output_road_edges,
    output_road_nodes,
    output_links,
    output_anchors,
    output_port_review,
):
    air, sea, river = read_facilities(airports, maritime, iww)
    areas = gpd.read_parquet(areas).to_crs(4326).reset_index(drop=True)
    selected_edges = gpd.read_parquet(road_edges)
    selected_nodes = gpd.read_parquet(road_nodes)
    review = []

    # 1-2. Match areas and anchors.
    air_match = match_airports(air, areas).set_index("id")
    sea_match = match_areas(sea, areas, 2000).set_index("id")
    river_match = match_areas(river, areas, 2000).set_index("id")
    sea_recipe = recipe_anchors(
        sea[sea_match.loc[sea.id, "osm_area"].isna().to_numpy()],
        json.loads(Path(port_recipe).read_text()),
        review,
    )

    facilities = []
    for row in air.itertuples():
        match = air_match.loc[row.id]
        if match.osm_area is not None:
            anchor, source = airport_anchor(match.osm_area, areas, selected_nodes)
        else:
            anchor, source = row.geometry, "source"
        facilities.append(
            {"id": row.id, "mode": "air", "point": anchor, "anchor_source": source,
             "osm_area": match.osm_area, "area_osm_id": match.area_osm_id, "match": match.match,
             "source_point": row.geometry, "name": row.name}
        )
    for frame, match_table, mode in ((sea, sea_match, "sea"), (river, river_match, "IWW")):
        for row in frame.itertuples():
            match = match_table.loc[row.id]
            if match.osm_area is not None:
                source = "port node (OSM port area)"
                point = row.geometry
            elif row.id in sea_recipe:
                source, point = "v3 authored access point", sea_recipe[row.id]
            else:
                source, point = "port node", row.geometry
            facilities.append(
                {"id": row.id, "mode": mode, "point": point, "anchor_source": source,
                 "osm_area": match.osm_area, "area_osm_id": match.area_osm_id,
                 "match": match.match, "source_point": row.geometry, "name": row.name}
            )
    facilities = gpd.GeoDataFrame(facilities, geometry="point", crs=4326)
    country_index = BoundaryIndex(read_boundaries(boundaries))
    facilities["iso3"] = assign_iso3(facilities.point, country_index).iso3

    # 3. Access roads and paths. One search over the full topology finds,
    # within ACCESS_PATH_LIMIT_M, the path from every road node to the
    # selected network; access roads come from one country's edges at a time.
    graph, table = read_graph(topology_edges, columns=())
    del table
    _, predecessors = graph.search(
        graph.codes(node_refs(selected_nodes.id.to_numpy())), ACCESS_PATH_LIMIT_M
    )
    sources = np.zeros(graph.n, dtype=bool)
    sources[graph.codes(node_refs(selected_nodes.id.to_numpy()))] = True
    links, path_rows = [], {}
    node_tree = selected_nodes.sindex
    for iso3, group in facilities.groupby("iso3"):
        edges = None
        if group.osm_area.notna().any():
            edges = read_edges(
                topology_edges,
                filters=[[("from_iso_a3", "=", iso3)], [("to_iso_a3", "=", iso3)]],
                columns=["id", "from_id", "to_id", "osm_way_id", "geometry"],
            )
        for facility in group.itertuples():
            made = 0
            if edges is not None and len(edges) and facility.osm_area is not None:
                roads = access_roads(facility.osm_area, facility.point, edges)
                # Keep roads that reach the selected network; prefer those
                # crossing the area boundary over those merely nearby.
                codes = graph.codes(node_refs(roads.node.to_numpy())) if len(roads) else np.array([], int)
                reachable = (codes >= 0) & (
                    sources[np.maximum(codes, 0)] | (predecessors[np.maximum(codes, 0)] >= 0)
                )
                roads = preferred_access(roads[reachable])
                codes = graph.codes(node_refs(roads.node.to_numpy())) if len(roads) else []
                for road, code in zip(roads.itertuples(), codes):
                    for row in graph.path_rows(predecessors, code):
                        path_rows.setdefault(int(row), set()).add(facility.id)
                    end = Point(road.node_point)
                    links.append(
                        {"from_id": facility.id, "to_id": road.node,
                         "mode": facility.mode,
                         "access": "OSM area access road" if road.crosses
                         else "OSM road near area",
                         "osm_way_id": road.osm_way_id,
                         "geometry": LineString([facility.point, end])}
                    )
                    made += 1
            if made == 0:
                # Nearest selected road node within 3 km of the anchor.
                zone = buffer_m(facility.point, NEAREST_ROAD_M)
                near = selected_nodes.iloc[node_tree.query(zone, predicate="intersects")]
                if len(near):
                    distance = near.geometry.apply(lambda g: geodesic_distance(facility.point, g))
                    if distance.min() <= NEAREST_ROAD_M:
                        node = near.loc[distance.idxmin()]
                        links.append(
                            {"from_id": facility.id, "to_id": node.id,
                             "mode": facility.mode, "access": "nearest road within 3 km",
                             "osm_way_id": None,
                             "geometry": LineString([facility.point, node.geometry])}
                        )
        print(f"{iso3}: {len(group)} facilities", flush=True)
    del graph, predecessors

    links = gpd.GeoDataFrame(links, geometry="geometry", crs=4326)
    links["length_m"] = links.geometry.map(GEOD.geometry_length).round(2)
    links = links.drop_duplicates(["from_id", "to_id"])
    iso = facilities.set_index("id").iso3
    links["from_iso3"] = links.from_id.map(iso)

    # Add the access paths to the selected road network.
    path_edges = read_rows(topology_edges, list(path_rows))
    path_edges["access_for"] = [
        "/".join(sorted(path_rows[row])) for row in sorted(path_rows)
    ]
    access_for = path_edges.set_index("id").access_for
    selected_ids = set(selected_edges.id)
    additions = path_edges[~path_edges.id.isin(selected_ids)]
    road_edges_out = selected_edges
    if len(additions):
        road_edges_out = gpd.GeoDataFrame(
            pd.concat(
                [selected_edges, additions[selected_edges.columns]], ignore_index=True
            ),
            geometry="geometry",
            crs=selected_edges.crs,
        )
        ends = set(additions.from_id) | set(additions.to_id)
        added_nodes = read_nodes(topology_nodes, ids=ends - set(selected_nodes.id))
        selected_nodes = gpd.GeoDataFrame(
            pd.concat([selected_nodes, added_nodes], ignore_index=True),
            geometry="geometry",
            crs=selected_nodes.crs,
        )
    road_edges_out["access_for"] = road_edges_out.id.map(access_for)
    new = additions.id
    road_iso = selected_nodes.set_index("id").iso_a3
    links["to_iso3"] = links.to_id.map(road_iso)
    road_edges_out.to_parquet(output_road_edges)
    selected_nodes.to_parquet(output_road_nodes)
    links.to_file(output_links, driver="GPKG")

    # Anchored airport network: move nodes, rebuild route lines, re-attribute ISO3.
    air_nodes = read_layer(airports, "nodes").to_crs(4326)
    air_edges = read_layer(airports, "edges").to_crs(4326)
    anchors = facilities[facilities["mode"] == "air"].set_index("id")
    air_nodes["source_lon"] = air_nodes.geometry.x
    air_nodes["source_lat"] = air_nodes.geometry.y
    air_nodes["anchor_source"] = air_nodes.id.map(anchors.anchor_source)
    air_nodes["geometry"] = air_nodes.id.map(anchors.point)
    air_nodes = gpd.GeoDataFrame(air_nodes, geometry="geometry", crs=4326)
    air_nodes = add_iso_code(air_nodes, country_index)
    points = air_nodes.set_index("id").geometry
    air_edges["geometry"] = [
        LineString([points[a], points[b]]) for a, b in zip(air_edges.from_id, air_edges.to_id)
    ]
    iso = air_nodes.set_index("id").iso3
    air_edges["from_iso3"] = air_edges.from_id.map(iso)
    air_edges["to_iso3"] = air_edges.to_id.map(iso)
    write_layer(air_nodes, output_airports, "nodes")
    write_layer(air_edges, output_airports, "edges")

    summary = facilities.drop(columns=["osm_area"]).assign(
        lon=lambda f: f.point.x,
        lat=lambda f: f.point.y,
        source_lon=lambda f: f.source_point.map(lambda p: p.x),
        source_lat=lambda f: f.source_point.map(lambda p: p.y),
        links=lambda f: f.id.map(links.groupby("from_id").size()).fillna(0).astype(int),
    )
    pd.DataFrame(summary.drop(columns=["point", "source_point"])).to_csv(
        output_anchors, index=False
    )
    unanchored = summary[
        (summary["mode"] == "sea") & (summary.anchor_source == "port node")
    ]
    for row in unanchored.itertuples():
        review.append(
            {"reason": "no OSM port area and no v3 access point", "port_id": row.id,
             "port_name": row.name, "source_lon": row.source_lon,
             "source_lat": row.source_lat, "links": row.links}
        )
    help_text = (
        "To fix a port: edit manual_edits/port_access_points.json - set `source` "
        "to [source_lon, source_lat] from this file and `anchor` to the land-side "
        "access point; add an entry for ports not yet listed. Rebuild to apply."
    )
    review = pd.DataFrame(review)
    review.insert(0, "how_to_fix", help_text)
    review.to_csv(output_port_review, index=False)
    print(
        f"{len(links)} access links; {len(new)} access-path edges added; "
        f"{len(review)} ports to review"
    )
    print(summary.groupby(["mode", "anchor_source"]).size().to_string())


if __name__ == "__main__":
    main()
