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


def sjoin_nearest_geodesic(left, right, max_m=np.inf):
    """``gpd.sjoin_nearest(left, right, how="left")`` for points, by geodesic distance.

    Same columns as geopandas (``index_right``; overlapping names suffixed
    ``_left``/``_right``); rows whose nearest point is further than ``max_m``
    geodesic metres stay unmatched (NaN). Ties keep one match.
    """
    import pandas as pd

    overlap = (set(left.columns) & set(right.columns)) - {"geometry"}
    joined = left.rename(columns={c: f"{c}_left" for c in overlap})
    others = right.drop(columns=right.geometry.name).rename(
        columns={c: f"{c}_right" for c in overlap}
    )
    others.insert(0, "index_right", right.index)
    if len(left) and len(right):
        position, distance = nearest_geodesic(left.geometry, right.geometry)
        matched = others.iloc[position].reset_index(drop=True)
        matched = matched.astype(object)
        matched.loc[distance > max_m, :] = np.nan
    else:
        matched = pd.DataFrame(np.nan, index=range(len(left)), columns=others.columns)
    matched.index = left.index
    matched = matched.infer_objects()
    for column in others.columns:
        joined[column] = matched[column]
    return joined


def local_metric_crs(geometries):
    """An azimuthal equidistant CRS centred on ``geometries`` (any CRS).

    Planar operations in it (buffers, lengths) are in metres, accurate to
    well under 1% within a few hundred km of the centre; use it where a
    geodesic buffer is needed.
    """
    from pyproj import CRS

    xmin, ymin, xmax, ymax = to_lonlat(geometries).total_bounds
    return CRS.from_proj4(
        f"+proj=aeqd +lat_0={(ymin + ymax) / 2} +lon_0={(xmin + xmax) / 2} "
        "+datum=WGS84 +units=m +no_defs"
    )


def _unit_vectors(lon, lat):
    lon, lat = np.radians(np.asarray(lon)), np.radians(np.asarray(lat))
    return np.column_stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)])


class NearestLonLat:
    """Geodesically nearest of many target lon/lat points, for repeated queries.

    Candidates come from a k-d tree on the unit sphere (chord length ranks like
    great-circle distance); the ``k`` nearest are re-measured on the ellipsoid.
    """

    def __init__(self, x, y):
        from scipy.spatial import cKDTree

        self.x, self.y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
        self.tree = cKDTree(_unit_vectors(self.x, self.y)) if len(self.x) else None

    def query(self, x, y, k=8):
        """Position of each point's nearest target, and the distance in metres."""
        x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
        if len(x) == 0 or self.tree is None:
            return np.zeros(len(x), dtype=int), np.full(len(x), np.inf)
        k = min(k, len(self.x))
        _, idx = self.tree.query(_unit_vectors(x, y), k=k)
        idx = np.asarray(idx).reshape(len(x), k)
        best = np.full(len(x), np.inf)
        best_idx = np.zeros(len(x), dtype=int)
        for column in range(k):
            candidates = idx[:, column]
            _, _, d = GEOD.inv(x, y, self.x[candidates], self.y[candidates])
            better = d < best
            best[better] = d[better]
            best_idx[better] = candidates[better]
        return best_idx, best


def nearest_geodesic(points, targets, k=8):
    """Position in ``targets`` of each point's geodesically nearest target, and
    the distance in metres. Both are point GeoSeries in any CRS.
    """
    p, t = to_lonlat(points), to_lonlat(targets)
    return NearestLonLat(t.x.values, t.y.values).query(p.x.values, p.y.values, k=k)


def nearest_join(left, right):
    """Geodesic ``ckdnearest``: ``left`` (index reset) with the columns of its
    nearest ``right`` point appended, then ``dist`` in geodesic metres.

    Column order matches ``aftdb.utils.ckdnearest``; geometry stays ``left``'s.
    """
    import pandas as pd

    position, distance = nearest_geodesic(left.geometry, right.geometry)
    columns = right.drop(columns=right.geometry.name)
    if len(right):
        nearest = columns.iloc[position].reset_index(drop=True)
    else:
        nearest = pd.DataFrame(np.nan, index=range(len(left)), columns=columns.columns)
    return pd.concat(
        [left.reset_index(drop=True), nearest, pd.Series(distance, name="dist")], axis=1
    )


def nearest_within(points, targets, max_m, target_id="id"):
    """For each point, the nearest target and its geodesic distance, if within ``max_m``.

    ``points`` and ``targets`` are GeoDataFrames of points in any CRS. Returns
    a DataFrame aligned with ``points``: ``target`` (the target's
    ``target_id`` or None) and ``distance_m``.
    """
    import pandas as pd

    result = pd.DataFrame({"target": None, "distance_m": np.inf}, index=points.index)
    if len(points) == 0 or len(targets) == 0:
        return result
    best_idx, best = nearest_geodesic(points.geometry, targets.geometry)
    within = best <= max_m
    ids = targets[target_id].to_numpy()[best_idx]
    result["target"] = np.where(within, ids, None)
    result["distance_m"] = np.where(within, best, np.inf)
    return result
