"""Country attribution and geographic scope, shared by every mode.

One boundary layer (``data/boundaries/africa_adm0.gpkg``, rule
``africa_boundaries``) attributes every feature: USGS Africa ADM0, the scope
parts (e.g. Mayotte), then Natural Earth for non-African countries.
"""

import json

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from shapely.geometry import box

from aftdb.geo import GEOD, to_lonlat

# Natural Earth codes that differ from ISO 3166-1 alpha-3.
CORRECTIONS = {"SDS": "SSD", "SAH": "ESH", "SOL": "SOM", "PSX": "PSE", "KOS": "XKX"}


def read_boundaries(path):
    """The boundary layer in EPSG:4326 with ``iso3`` and ``country`` columns."""
    frame = gpd.read_file(path).to_crs(4326)
    frame = frame.rename(columns={"DsgAttr03": "iso3", "Country": "country"})
    return frame[["iso3", "country", "geometry"]].reset_index(drop=True)


# Degrees; the simplified boundaries only narrow the nearest-country search.
SIMPLIFY = 0.01


class BoundaryIndex:
    """Spatial indexes over the boundary layer for fast country lookup.

    Polygons are cut into 1-degree tiles, so point-in-polygon and distance
    tests touch a small piece of coastline; a ~1 km simplified copy narrows
    the nearest-country search.
    """

    def __init__(self, boundaries, tile_degrees=1.0):
        self.iso3 = boundaries.iso3.to_numpy()
        self.country = boundaries.country.to_numpy()
        geometries = boundaries.geometry.values
        xmin, ymin, xmax, ymax = boundaries.total_bounds
        xs = np.arange(np.floor(xmin), xmax + tile_degrees, tile_degrees)
        ys = np.arange(np.floor(ymin), ymax + tile_degrees, tile_degrees)
        cells = shapely.box(*np.meshgrid(xs, ys), *np.meshgrid(xs + tile_degrees, ys + tile_degrees))
        cells = cells.ravel()
        cell_tree = shapely.STRtree(cells)
        polygon, cell = cell_tree.query(geometries, predicate="intersects")
        pieces = shapely.intersection(geometries[polygon], cells[cell])
        keep = ~shapely.is_empty(pieces)
        self.tiles = pieces[keep]
        self.tile_owner = polygon[keep]
        shapely.prepare(self.tiles)
        self.tile_tree = shapely.STRtree(self.tiles)
        self.coarse = shapely.simplify(geometries, SIMPLIFY)
        self.coarse_tree = shapely.STRtree(self.coarse)

    def owners(self, points):
        """Index of the boundary polygon for each lon/lat point, and whether
        the point lies inside it (False: the nearest polygon was taken)."""
        owner = np.full(len(points), -1)
        found, tile = self.tile_tree.query(points, predicate="intersects")
        owner[found[::-1]] = self.tile_owner[tile[::-1]]  # first match wins
        contained = owner >= 0
        missing = np.flatnonzero(~contained)
        if len(missing):
            lost = points[missing]
            (which, _), distance = self.coarse_tree.query_nearest(
                lost, return_distance=True, all_matches=False
            )
            planar = np.empty(len(lost))
            planar[which] = distance
            # The simplified copy (within SIMPLIFY degrees of the real
            # boundaries) only bounds the search; distances are measured to
            # the full-resolution tiles. A geodesically nearer polygon can be
            # planar-farther by up to 1/cos(latitude).
            latitude = np.abs(shapely.get_y(lost))
            reach = (planar + 2 * SIMPLIFY) / np.maximum(np.cos(np.radians(latitude)), 0.1)
            pair_point, pair_tile = self.tile_tree.query(lost, predicate="dwithin", distance=reach)
            lines = shapely.shortest_line(lost[pair_point], self.tiles[pair_tile])
            start = shapely.get_point(lines, 0)
            end = shapely.get_point(lines, 1)
            _, _, metres = GEOD.inv(
                shapely.get_x(start), shapely.get_y(start), shapely.get_x(end), shapely.get_y(end)
            )
            pairs = pd.DataFrame(
                {"point": pair_point, "polygon": self.tile_owner[pair_tile], "m": metres}
            )
            best = pairs.loc[pairs.groupby("point").m.idxmin()]
            owner[missing[best.point.to_numpy()]] = best.polygon.to_numpy()
        return owner, contained


def assign_iso3(geometries, boundaries):
    """``iso3`` and ``country`` for each geometry: containing polygon, else nearest.

    ``geometries`` is a GeoSeries/GeoDataFrame in any CRS; ``boundaries`` a
    ``BoundaryIndex``, the frame from ``read_boundaries``, or a path to it.
    Points use their location; other geometries their representative point.
    Features outside every polygon (e.g. offshore) take the geodesically
    nearest polygon; ``contained`` is False for those. Returns a DataFrame
    aligned with the input index.
    """
    if not isinstance(boundaries, BoundaryIndex):
        if not isinstance(boundaries, gpd.GeoDataFrame):
            boundaries = read_boundaries(boundaries)
        boundaries = BoundaryIndex(boundaries)
    series = to_lonlat(geometries.geometry if hasattr(geometries, "geometry") else geometries)
    points = series.values
    not_point = shapely.get_type_id(points) != 0
    points = np.where(not_point, shapely.point_on_surface(points), points)
    owner, contained = boundaries.owners(points)
    return pd.DataFrame(
        {"iso3": boundaries.iso3[owner], "country": boundaries.country[owner],
         "contained": contained},
        index=series.index,
    )


def add_iso_code(frame, boundaries):
    """A copy of ``frame`` with its ``iso3`` and ``country`` columns (re)set."""
    frame = frame.copy()
    codes = assign_iso3(frame.geometry, boundaries)
    frame["iso3"] = codes["iso3"].to_numpy()
    frame["country"] = codes["country"].to_numpy()
    return frame


def in_scope_parts(geometries, scope_path):
    """True where a point lies in one of the scope's ``include_parts`` boxes.

    Sources file the Canaries, Madeira, Ceuta and Melilla under Europe and
    Réunion/Mayotte under France; ``africa_scope.json`` lists them with tight
    bounding boxes. Combine with each source's own Africa test.
    """
    with open(scope_path, encoding="utf8") as stream:
        parts = json.load(stream)["include_parts"]
    geometries = to_lonlat(geometries)
    inside = np.zeros(len(geometries), dtype=bool)
    for part in parts:
        inside |= geometries.within(box(*part["bbox"])).to_numpy()
    return inside
