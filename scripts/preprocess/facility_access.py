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
    GEOD,
    SparseGraph,
    access_roads,
    preferred_access,
    airport_anchor,
    buffer_m,
    geodesic_m,
    match_airports,
    match_areas,
)
from aftdb.utils import add_iso_code

NEAREST_ROAD_M = 3000.0


def read_facilities(airports, maritime, iww):
    air = gpd.read_file(airports, layer="nodes").to_crs(4326)
    sea = gpd.read_file(maritime, layer="nodes").to_crs(4326)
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
            if geodesic_m(port.geometry, entry.geometry) <= 1.0:
                anchors[port.id] = Point(entry.anchor)
                used.add(entry.Index)
                break
    for entry in sources.drop(index=list(used)).itertuples():
        # The recorded source point no longer matches: the port moved in the
        # source (or was dropped). List it, with the nearest current port.
        if len(ports):
            distance = ports.geometry.apply(lambda g: geodesic_m(g, entry.geometry))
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
@click.option("--airports", required=True, type=click.Path(exists=True))
@click.option("--maritime", required=True, type=click.Path(exists=True))
@click.option("--iww", required=True, type=click.Path(exists=True))
@click.option("--areas", required=True, type=click.Path(exists=True))
@click.option("--port-recipe", required=True, type=click.Path(exists=True))
@click.option("--road-edges", required=True, type=click.Path(exists=True))
@click.option("--road-nodes", required=True, type=click.Path(exists=True))
@click.option("--country-cache", required=True, type=click.Path(exists=True))
@click.option("--boundaries", required=True, type=click.Path(exists=True))
@click.option("--output-airports", required=True, type=click.Path())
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
    country_cache,
    boundaries,
    output_airports,
    output_road_edges,
    output_road_nodes,
    output_links,
    output_anchors,
    output_port_review,
):
    cache = Path(country_cache)
    air, sea, river = read_facilities(airports, maritime, iww)
    areas = gpd.read_parquet(areas).to_crs(4326).reset_index(drop=True)
    selected_edges = gpd.read_parquet(road_edges)
    selected_nodes = gpd.read_parquet(road_nodes)
    selected_ids = set(selected_nodes.id)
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
    countries = gpd.read_file(boundaries)
    located = gpd.sjoin_nearest(
        facilities[["id", "point"]].to_crs(3395),
        countries[["ADM0_A3", "geometry"]].to_crs(3395),
    )
    facilities["iso3"] = located[~located.index.duplicated()].ADM0_A3

    # 3. Access roads and paths, one country topology at a time.
    links, path_edges = [], {}
    node_points = selected_nodes.set_index("id").geometry
    node_tree = selected_nodes.sindex
    for iso3, group in facilities.groupby("iso3"):
        country = cache / iso3
        edges = nodes = graph = None
        if country.exists() and group.osm_area.notna().any():
            edges = gpd.read_parquet(country / "edges.parquet")
            nodes = gpd.read_parquet(country / "nodes.parquet").set_index("id").geometry
            graph = SparseGraph(edges)
            search = graph.nearest_sources(
                [n for n in selected_ids if n in graph.vertex.index], ACCESS_PATH_LIMIT_M
            )
        for facility in group.itertuples():
            made = 0
            if graph is not None and facility.osm_area is not None and search is not None:
                distance, predecessors, _ = search
                roads = access_roads(facility.osm_area, facility.point, edges)
                # Keep roads that reach the published network; prefer those
                # crossing the area boundary over those merely nearby.
                codes = roads.node.map(graph.vertex)
                reachable = codes.notna() & codes.map(
                    lambda c: c == c and bool(np.isfinite(distance[int(c)]))
                )
                roads = preferred_access(roads[reachable.astype(bool)])
                for road in roads.itertuples():
                    path = graph.path_edges(predecessors, road.node)
                    for edge in path:
                        path_edges.setdefault(edge, set()).add(facility.id)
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
                # Nearest published road node within 3 km of the anchor.
                zone = buffer_m(facility.point, NEAREST_ROAD_M)
                near = selected_nodes.iloc[node_tree.query(zone, predicate="intersects")]
                if len(near):
                    distance = near.geometry.apply(lambda g: geodesic_m(facility.point, g))
                    if distance.min() <= NEAREST_ROAD_M:
                        node = near.loc[distance.idxmin()]
                        links.append(
                            {"from_id": facility.id, "to_id": node.id,
                             "mode": facility.mode, "access": "nearest road within 3 km",
                             "osm_way_id": None,
                             "geometry": LineString([facility.point, node.geometry])}
                        )
        print(f"{iso3}: {len(group)} facilities", flush=True)

    links = gpd.GeoDataFrame(links, geometry="geometry", crs=4326)
    links["length_m"] = links.geometry.map(GEOD.geometry_length).round(2)
    links = links.drop_duplicates(["from_id", "to_id"])
    iso = facilities.set_index("id").iso3
    links["from_iso3"] = links.from_id.map(iso)

    # Add access paths to the published road network.
    selected_ids = set(selected_edges.id)
    new = {e for e in path_edges if e not in selected_ids}
    additions = []
    added_nodes = []
    if new:
        for iso3 in sorted(set(facilities.iso3)):
            if not (cache / iso3).exists():
                continue
            part = gpd.read_parquet(
                cache / iso3 / "edges.parquet", filters=[("id", "in", list(new))]
            )
            if len(part):
                additions.append(part)
                ends = list(set(part.from_id) | set(part.to_id))
                added_nodes.append(
                    gpd.read_parquet(
                        cache / iso3 / "nodes.parquet", filters=[("id", "in", ends)]
                    )
                )
    road_edges_out = selected_edges.copy()
    if additions:
        additions = pd.concat(additions, ignore_index=True).drop_duplicates("id")
        road_edges_out = gpd.GeoDataFrame(
            pd.concat(
                [road_edges_out, additions[[c for c in road_edges_out.columns if c in additions]]],
                ignore_index=True,
            ),
            geometry="geometry",
            crs=selected_edges.crs,
        )
        selected_nodes = gpd.GeoDataFrame(
            pd.concat([selected_nodes] + added_nodes, ignore_index=True).drop_duplicates("id"),
            geometry="geometry",
            crs=selected_nodes.crs,
        )
    road_edges_out["access_for"] = road_edges_out.id.map(
        pd.Series({e: "/".join(sorted(f)) for e, f in path_edges.items()}, dtype=object)
    )
    road_iso = selected_nodes.set_index("id").iso_a3
    links["to_iso3"] = links.to_id.map(road_iso)
    road_edges_out.to_parquet(output_road_edges)
    selected_nodes.to_parquet(output_road_nodes)
    links.to_file(output_links, driver="GPKG")

    # Anchored airport network: move nodes, rebuild route lines, re-attribute ISO3.
    air_nodes = gpd.read_file(airports, layer="nodes").to_crs(4326)
    air_edges = gpd.read_file(airports, layer="edges").to_crs(4326)
    anchors = facilities[facilities["mode"] == "air"].set_index("id")
    air_nodes["source_lon"] = air_nodes.geometry.x
    air_nodes["source_lat"] = air_nodes.geometry.y
    air_nodes["anchor_source"] = air_nodes.id.map(anchors.anchor_source)
    air_nodes["geometry"] = air_nodes.id.map(anchors.point)
    air_nodes = gpd.GeoDataFrame(air_nodes, geometry="geometry", crs=4326)
    air_nodes = add_iso_code(air_nodes, "id", boundaries).drop(
        columns=["index", "index_right"], errors="ignore"
    )
    points = air_nodes.set_index("id").geometry
    air_edges["geometry"] = [
        LineString([points[a], points[b]]) for a, b in zip(air_edges.from_id, air_edges.to_id)
    ]
    iso = air_nodes.set_index("id").iso3
    air_edges["from_iso3"] = air_edges.from_id.map(iso)
    air_edges["to_iso3"] = air_edges.to_id.map(iso)
    air_nodes.to_file(output_airports, layer="nodes", driver="GPKG")
    air_edges.to_file(output_airports, layer="edges", driver="GPKG")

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
