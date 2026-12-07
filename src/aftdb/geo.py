"""WGS84 geodesic measurement helpers shared by every mode.

All published lengths and every distance threshold use these (not a
projected, e.g. World Mercator, measure).
"""

import math

import geopandas as gpd
import numpy as np
import shapely
from pyproj import Geod
from shapely.ops import nearest_points

GEOD = Geod(ellps="WGS84")
METRES_PER_DEGREE = 111_320.0


def to_lonlat(geometries):
    """A GeoSeries in EPSG:4326 (unchanged when it has no CRS)."""
    geometries = gpd.GeoSeries(geometries)
    if geometries.crs is not None and not geometries.crs.equals("EPSG:4326"):
        geometries = geometries.to_crs(4326)
    return geometries


def geodesic_lengths(geometries):
    """Geodesic length in metres of each line in a GeoSeries (any CRS).

    Vectorised over all segments, so it is fast for millions of edges.
    """
    geometries = to_lonlat(geometries)
    coords, index = shapely.get_coordinates(np.asarray(geometries.values), return_index=True)
    total = np.zeros(len(geometries))
    if len(coords) < 2:
        return total
    same = index[1:] == index[:-1]
    _, _, distance = GEOD.inv(
        coords[:-1, 0][same], coords[:-1, 1][same], coords[1:, 0][same], coords[1:, 1][same]
    )
    np.add.at(total, index[:-1][same], distance)
    return total


def geodesic_length(geometry):
    """Geodesic length in metres of one lon/lat geometry."""
    return GEOD.geometry_length(geometry)


def geodesic_distances(points_a, points_b):
    """Geodesic distance in metres between paired points (any CRS)."""
    a, b = to_lonlat(points_a), to_lonlat(points_b)
    _, _, distance = GEOD.inv(a.x.values, a.y.values, b.x.values, b.y.values)
    return distance


def geodesic_distance(a, b):
    """Geodesic distance in metres between two lon/lat shapely points."""
    return GEOD.inv(a.x, a.y, b.x, b.y)[2]


def degrees_for(metres, latitude):
    """A radius in degrees that covers ``metres`` in any direction at ``latitude``."""
    scale = max(math.cos(math.radians(latitude)), 0.01)
    return 1.05 * metres / (METRES_PER_DEGREE * scale)


def buffer_m(geometry, metres):
    """Buffer a lon/lat geometry generously enough to cover ``metres``.

    Use it to find candidates, then test them with a geodesic distance.
    """
    return geometry.buffer(degrees_for(metres, geometry.centroid.y))


def nearest_point(geometry, point):
    """The point of ``geometry`` nearest ``point`` (planar, lon/lat)."""
    return nearest_points(geometry, point)[0]


def distance_to(geometry, point):
    """Geodesic metres from ``point`` to the nearest point of ``geometry``."""
    return geodesic_distance(point, nearest_point(geometry, point))


def sjoin_nearest_geodesic(left, right, max_m):
    """``gpd.sjoin_nearest(how="left")`` with a geodesic ``max_m`` threshold.

    The nearest feature is found in the frames' CRS (lon/lat or projected),
    searching generously; matches further than ``max_m`` geodesic metres are
    dropped and the row kept unmatched.
    """
    if left.crs is not None and left.crs.is_geographic:
        latitude = float(np.abs(to_lonlat(left.geometry).y).max()) if len(left) else 0.0
        search = degrees_for(max_m, latitude)
    else:
        # Mercator overstates distance by up to 1/cos(latitude).
        search = max_m * 1.5
    joined = gpd.sjoin_nearest(left, right, how="left", max_distance=search)
    matched = joined["index_right"].notna()
    if matched.any():
        targets = right.geometry.loc[joined.loc[matched, "index_right"].astype(int)]
        distance = geodesic_distances(
            gpd.GeoSeries(joined.loc[matched].geometry.values, crs=left.crs),
            gpd.GeoSeries(targets.values, crs=right.crs),
        )
        too_far = joined.index[matched][distance > max_m]
        overlap = (set(left.columns) & set(right.columns)) - {"geometry"}
        right_columns = (
            ["index_right"]
            + [f"{c}_right" for c in overlap]
            + [c for c in right.columns if c not in overlap and c != "geometry"]
        )
        joined.loc[too_far, right_columns] = np.nan
        joined = joined[~(joined.index.duplicated() & joined.index.isin(too_far))]
    return joined


def nearest_within(points, targets, max_m, target_id="id"):
    """For each point, the nearest target and its geodesic distance, if within ``max_m``.

    ``points`` and ``targets`` are GeoDataFrames of points in any CRS. Returns
    a DataFrame aligned with ``points``: ``target`` (the target's
    ``target_id`` or None) and ``distance_m``.
    """
    import pandas as pd
    from scipy.spatial import cKDTree

    p, t = to_lonlat(points.geometry), to_lonlat(targets.geometry)
    result = pd.DataFrame({"target": None, "distance_m": np.inf}, index=points.index)
    if len(p) == 0 or len(t) == 0:
        return result
    # Candidates on the unit sphere (chord distance ranks like geodesic).
    def xyz(series):
        lon, lat = np.radians(series.x.values), np.radians(series.y.values)
        return np.column_stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)])

    tree = cKDTree(xyz(t))
    k = min(8, len(t))
    _, idx = tree.query(xyz(p), k=k)
    idx = idx.reshape(len(p), k)
    best = np.full(len(p), np.inf)
    best_idx = np.zeros(len(p), dtype=int)
    for column in range(k):
        candidates = idx[:, column]
        _, _, d = GEOD.inv(p.x.values, p.y.values, t.x.values[candidates], t.y.values[candidates])
        better = d < best
        best[better] = d[better]
        best_idx[better] = candidates[better]
    within = best <= max_m
    ids = targets[target_id].to_numpy()[best_idx]
    result["target"] = np.where(within, ids, None)
    result["distance_m"] = np.where(within, best, np.inf)
    return result
