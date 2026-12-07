"""Land access for airports and ports from OSM areas.

A facility is matched to an OSM area (aerodrome, or a port area). Every OSM road
(any class) that crosses the area boundary or comes within ``ACCESS_BUFFER_M``
of it is an access road; each gets one link from the facility to that road's
node nearest the facility anchor (which may lie inside the area). Each access
node is joined to the published road network along the shortest path over the
full OSM topology; the path edges are added to the published network. Access
roads that cannot reach the published network (e.g. airside roads isolated
inside the aerodrome) are dropped.

Distances are geodesic (WGS84).
"""


import geopandas as gpd
import numpy as np
import pandas as pd

from aftdb.geo import GEOD, buffer_m, distance_to, geodesic_distance

ACCESS_BUFFER_M = 250.0
ACCESS_PATH_LIMIT_M = 30_000.0
# An access node further than this from the anchor belongs to a long road
# segment that only passes near the area; it is not an access road.
MAX_ACCESS_LINK_M = 5_000.0


def match_airports(airports, areas, iata_column="iata_code", max_m=5000):
    """Match each airport to an OSM aerodrome: IATA tag, containment, then nearest."""
    aerodromes = areas[areas.kind == "aerodrome"].reset_index(drop=True)
    by_iata = (
        aerodromes.dropna(subset=["iata"])
        .assign(iata=lambda f: f.iata.str.upper().str.strip())
        .drop_duplicates("iata")
        .set_index("iata")
    )
    rows = []
    for airport in airports.itertuples():
        point = airport.geometry
        code = str(getattr(airport, iata_column) or "").upper()
        match, method = None, None
        if code in by_iata.index:
            candidate = by_iata.loc[code]
            if geodesic_distance(point, candidate.geometry.representative_point()) < 50_000:
                match, method = candidate, "iata"
        if match is None:
            containing = aerodromes[aerodromes.contains(point)]
            if len(containing):
                match, method = containing.iloc[0], "contains"
        if match is None:
            near = aerodromes.iloc[
                aerodromes.sindex.query(buffer_m(point, max_m), predicate="intersects")
            ]
            if len(near):
                distance = near.geometry.apply(
                    lambda g: distance_to(g, point)
                )
                if distance.min() <= max_m:
                    match, method = near.loc[distance.idxmin()], "nearest"
        rows.append(
            {
                "id": airport.id,
                "area_osm_id": None if match is None else match.osm_id,
                "osm_area": None if match is None else match.geometry,
                "match": method,
            }
        )
    return pd.DataFrame(rows)


def match_areas(points, areas, max_m):
    """Match points (ports) to the OSM port area that contains them, else the nearest."""
    port_areas = areas[areas.kind == "port_area"].reset_index(drop=True)
    rows = []
    for facility in points.itertuples():
        point = facility.geometry
        match, method = None, None
        containing = port_areas.iloc[
            port_areas.sindex.query(point, predicate="intersects")
        ]
        if len(containing):
            match, method = containing.iloc[0], "contains"
        else:
            near = port_areas.iloc[
                port_areas.sindex.query(buffer_m(point, max_m), predicate="intersects")
            ]
            if len(near):
                distance = near.geometry.apply(
                    lambda g: distance_to(g, point)
                )
                if distance.min() <= max_m:
                    match, method = near.loc[distance.idxmin()], "nearest"
        rows.append(
            {
                "id": facility.id,
                "area_osm_id": None if match is None else match.osm_id,
                "osm_area": None if match is None else match.geometry,
                "match": method,
            }
        )
    return pd.DataFrame(rows)


def airport_anchor(area, areas, road_nodes):
    """The terminal in the aerodrome nearest a road node, else the aerodrome itself."""
    terminals = areas.iloc[areas.sindex.query(area, predicate="intersects")]
    terminals = terminals[terminals.kind == "terminal"]
    if len(terminals):
        points = terminals.geometry.representative_point()
        nearby = road_nodes.iloc[
            road_nodes.sindex.query(buffer_m(area, 3000), predicate="intersects")
        ]
        if len(nearby):
            distance = points.apply(
                lambda p: nearby.distance(p).min()  # degrees; ranking only
            )
            return points.loc[distance.idxmin()], "terminal"
        return points.iloc[0], "terminal"
    return area.representative_point(), "aerodrome"


def access_roads(area, anchor, edges):
    """Access roads of ``area``: one (osm_way_id, node) per OSM way.

    A way counts if it crosses the area boundary (``crosses``) or comes within
    ACCESS_BUFFER_M of it from outside; ways lying entirely inside the area do
    not. Callers prefer crossing ways and use the nearby ones only when no
    crossing way reaches the network (see ``preferred_access``). Its access node is the way's node nearest the anchor; ways whose
    nearest node is over MAX_ACCESS_LINK_M away are skipped.
    """
    zone = buffer_m(area, ACCESS_BUFFER_M)
    candidates = edges.iloc[edges.sindex.query(zone, predicate="intersects")]
    rows = []
    for way, group in candidates.groupby("osm_way_id"):
        line = group.geometry.union_all()
        if line.difference(area).is_empty:
            continue
        ends = pd.concat(
            [
                pd.DataFrame(
                    {
                        "node": group.from_id,
                        "point": group.geometry.map(lambda g: g.coords[0]),
                    }
                ),
                pd.DataFrame(
                    {
                        "node": group.to_id,
                        "point": group.geometry.map(lambda g: g.coords[-1]),
                    }
                ),
            ]
        ).drop_duplicates("node")
        distance = [
            GEOD.inv(anchor.x, anchor.y, x, y)[2] for x, y in ends.point.to_list()
        ]
        best = int(np.argmin(distance))
        if distance[best] > MAX_ACCESS_LINK_M:
            continue
        rows.append(
            {
                "osm_way_id": way,
                "node": ends.node.iloc[best],
                "node_point": ends.point.iloc[best],
                "anchor_distance_m": distance[best],
                "crosses": line.intersects(area),
            }
        )
    return pd.DataFrame(rows, columns=["osm_way_id", "node", "node_point",
                                       "anchor_distance_m", "crosses"])


def preferred_access(roads):
    """Roads crossing the area boundary if any, else the nearby ones."""
    if len(roads) and roads.crosses.any():
        return roads[roads.crosses]
    return roads


def to_geodataframe(rows, crs=4326):
    if not rows:
        return gpd.GeoDataFrame(columns=["geometry"], geometry="geometry", crs=crs)
    return gpd.GeoDataFrame(pd.DataFrame(rows), geometry="geometry", crs=crs)
