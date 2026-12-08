"""Terrain metrics for road edges from the Copernicus GLO-30 DEM.

Every edge is split at the DEM's cell boundaries (snail's
``split_linestring``). Each piece takes the slope and elevation of the cell
containing its midpoint, and is weighted by its length. Per edge:

- ``terrain_slope_mean_deg``, ``terrain_slope_p95_deg``,
  ``terrain_slope_max_deg``: length-weighted mean, 95th percentile and
  maximum of the terrain slope (degrees) under the road;
- ``terrain_elevation_range_m``: highest minus lowest cell elevation under it;
- ``terrain_elevation_start_m``, ``terrain_elevation_end_m``: the elevation
  of the cells at the edge's from and to ends;
- ``terrain_gradient_pct``: 100 × (end − start elevation) / length, the
  average along-road gradient from ``from_id`` to ``to_id``.

GLO-30 is a surface model (buildings and trees included) on a 1 arcsecond
grid. Slope is computed per 1° tile with Horn's method, using each row's
cell size in metres; cells on a tile's outer row/column use one-sided
differences. Pieces outside the published tiles (open sea) have no value.
"""

from pathlib import Path

import numpy as np
import rasterio

CELL = 1 / 3600
HALF = CELL / 2
TILE = 3600
# The global 1-arcsecond grid the GLO-30 tiles share (top-left at -180, 90,
# offset half a cell), as snail/rasterio (a, b, c, d, e, f).
TRANSFORM = (CELL, 0.0, -180 - HALF, 0.0, -CELL, 90 + HALF)
WIDTH, HEIGHT = 360 * TILE, 180 * TILE
COLUMNS = [
    "terrain_elevation_start_m", "terrain_elevation_end_m", "terrain_elevation_range_m",
    "terrain_gradient_pct", "terrain_slope_mean_deg", "terrain_slope_p95_deg",
    "terrain_slope_max_deg",
]


def cells(x, y):
    """Global (column, row) of the grid cell containing each lon/lat."""
    column = np.floor((np.asarray(x) - TRANSFORM[2]) / CELL).astype(np.int64)
    row = np.floor((TRANSFORM[5] - np.asarray(y)) / CELL).astype(np.int64)
    return column, row


def tile_name(tile_column, tile_row):
    lon, lat = tile_column - 180, 90 - tile_row - 1
    ns, ew = ("N" if lat >= 0 else "S"), ("E" if lon >= 0 else "W")
    return f"Copernicus_DSM_COG_10_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00_DEM"


def metres_per_degree(latitude):
    """Metres per degree of latitude and of longitude at ``latitude`` (WGS84)."""
    phi = np.radians(latitude)
    lat_m = 111132.92 - 559.82 * np.cos(2 * phi) + 1.175 * np.cos(4 * phi)
    lon_m = 111412.84 * np.cos(phi) - 93.5 * np.cos(3 * phi)
    return lat_m, lon_m


def slope_degrees(elevation, top_latitude):
    """Horn slope (degrees) of a north-up 1-arcsecond elevation array."""
    z = np.pad(elevation.astype(np.float32), 1, mode="edge")
    rows = elevation.shape[0]
    latitude = top_latitude - (np.arange(rows) + 0.5) * CELL
    lat_m, lon_m = metres_per_degree(latitude)
    dx = (lon_m * CELL).astype(np.float32)[:, None]
    dy = np.float32(np.mean(lat_m) * CELL)
    a, b, c = z[:-2, :-2], z[:-2, 1:-1], z[:-2, 2:]
    d, f = z[1:-1, :-2], z[1:-1, 2:]
    g, h, i = z[2:, :-2], z[2:, 1:-1], z[2:, 2:]
    dzdx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8 * dx)
    dzdy = ((g + 2 * h + i) - (a + 2 * b + c)) / (8 * dy)
    return np.degrees(np.arctan(np.hypot(dzdx, dzdy))).astype(np.float32)


class Tiles:
    """Elevation and slope arrays by tile, loaded on demand, a few kept."""

    def __init__(self, directory, available, keep=6):
        self.directory = Path(directory)
        self.available = set(available)
        self.keep = keep
        self.cache = {}

    def get(self, tile_column, tile_row):
        key = (int(tile_column), int(tile_row))
        if key in self.cache:
            self.cache[key] = self.cache.pop(key)  # most recent last
            return self.cache[key]
        name = tile_name(*key)
        if name not in self.available:
            value = None
        else:
            with rasterio.open(self.directory / f"{name}.tif") as dataset:
                elevation = dataset.read(1)
                top = dataset.transform.f + HALF
            value = (elevation, slope_degrees(elevation, top))
        self.cache[key] = value
        while len(self.cache) > self.keep:
            self.cache.pop(next(iter(self.cache)))
        return value

    def sample(self, column, row):
        """Elevation and slope at global cells; NaN outside published tiles."""
        column, row = np.asarray(column), np.asarray(row)
        elevation = np.full(len(column), np.nan, dtype=np.float32)
        slope = np.full(len(column), np.nan, dtype=np.float32)
        tile = (row // TILE) * 360 + (column // TILE)
        order = np.argsort(tile, kind="stable")
        bounds = np.flatnonzero(np.diff(tile[order])) + 1
        for chunk in np.split(order, bounds):
            if not len(chunk):
                continue
            arrays = self.get(column[chunk[0]] // TILE, row[chunk[0]] // TILE)
            if arrays is None:
                continue
            r, c = row[chunk] % TILE, column[chunk] % TILE
            elevation[chunk] = arrays[0][r, c]
            slope[chunk] = arrays[1][r, c]
        return elevation, slope


def weighted_stats(group, weight, value, count):
    """Per-group length-weighted mean, 95th percentile and max of ``value``.

    ``group`` holds each item's group (0..count-1); NaN values are ignored.
    """
    keep = ~np.isnan(value) & (weight > 0)
    group, weight, value = group[keep], weight[keep], value[keep]
    if len(value) == 0:
        empty = np.full(count, np.nan)
        return empty, empty.copy(), empty.copy()
    total = np.bincount(group, weights=weight, minlength=count)
    mean = np.bincount(group, weights=weight * value, minlength=count)
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = mean / total
    maximum = np.full(count, -np.inf)
    np.maximum.at(maximum, group, value)
    maximum[np.isinf(maximum)] = np.nan
    order = np.lexsort((value, group))
    group, weight, value = group[order], weight[order], value[order]
    cumulative = np.cumsum(weight)
    start = np.concatenate([[0], np.cumsum(np.bincount(group, minlength=count))[:-1]])
    before = np.where(start > 0, cumulative[np.maximum(start - 1, 0)], 0.0)
    within = cumulative - before[group]
    target = 0.95 * total[group]
    reached = within >= target - 1e-9
    # First item in each group reaching 95% of the group's weight.
    hits = np.flatnonzero(reached)
    first_hit = np.full(count, len(value))
    np.minimum.at(first_hit, group[hits], hits)
    p95 = np.where(first_hit < len(value), value[np.minimum(first_hit, len(value) - 1)], np.nan)
    return mean, p95, maximum


def group_range(group, value, count):
    keep = ~np.isnan(value)
    high = np.full(count, -np.inf)
    low = np.full(count, np.inf)
    np.maximum.at(high, group[keep], value[keep])
    np.minimum.at(low, group[keep], value[keep])
    result = high - low
    result[~np.isfinite(result)] = np.nan
    return result
