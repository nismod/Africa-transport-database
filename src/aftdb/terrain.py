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
  average along-road gradient from ``from_id`` to ``to_id``;
- ``terrain_grade_p95_pct``, ``terrain_grade_max_pct``: the along-road
  grade at a finer scale. The edge's elevation profile (its end cells and
  each piece's cell at the piece's midpoint, linearly interpolated) gives
  the absolute grade over 150 m windows every 50 m along the edge (the whole
  edge when it is shorter); the columns are the 95th percentile and maximum
  of those grades. Edges under 50 m, or with an end outside the DEM, have
  none;
- ``terrain_roadside_slope_mean_deg``, ``terrain_roadside_slope_p95_deg``,
  ``terrain_roadside_slope_max_deg``: terrain slope beside the road. The
  cells within two cells (about 50-60 m) of any cell the edge crosses, less
  the crossed cells themselves, each counted once per edge.

GLO-30 is a surface model (buildings and trees included) on a 1 arcsecond
grid. Slope is a derivative computed once per 1° tile (``glo30_slope.py``)
with Horn's method, using each row's cell size in metres and a one-cell
border from the neighbouring tiles; only cells at the edge of the published
tiles (open sea beyond) use one-sided differences. Slope tiles are stored as
uint16 hundredths of a degree. Pieces outside the published tiles (open sea)
have no value.
"""

from pathlib import Path

import numpy as np
import rasterio
from rasterio.windows import Window

CELL = 1 / 3600
HALF = CELL / 2
TILE = 3600
# The global 1-arcsecond grid the GLO-30 tiles share (top-left at -180, 90,
# offset half a cell), as snail/rasterio (a, b, c, d, e, f).
TRANSFORM = (CELL, 0.0, -180 - HALF, 0.0, -CELL, 90 + HALF)
WIDTH, HEIGHT = 360 * TILE, 180 * TILE
SLOPE_SCALE = 0.01  # degrees per stored unit
SLOPE_NODATA = 65535
COLUMNS = [
    "terrain_elevation_start_m", "terrain_elevation_end_m", "terrain_elevation_range_m",
    "terrain_gradient_pct", "terrain_slope_mean_deg", "terrain_slope_p95_deg",
    "terrain_slope_max_deg", "terrain_grade_p95_pct", "terrain_grade_max_pct",
    "terrain_roadside_slope_mean_deg", "terrain_roadside_slope_p95_deg",
    "terrain_roadside_slope_max_deg",
]
GRADE_WINDOW_M = 150.0
GRADE_STEP_M = 50.0
GRADE_MIN_LENGTH_M = 50.0
ROADSIDE_RADIUS = 2  # cells either side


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


def slope_name(dem_name):
    """The slope tile's name for a DEM tile's name."""
    return dem_name.replace("_DEM", "_SLOPE")


def horn_slope(z, top_latitude):
    """Horn slope (degrees) of the interior of a padded north-up array.

    ``z`` holds one extra row and column on every side; ``top_latitude`` is
    the latitude of the top edge of the interior.
    """
    z = z.astype(np.float32)
    rows = z.shape[0] - 2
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


def slope_degrees(elevation, top_latitude):
    """Horn slope (degrees) of a north-up 1-arcsecond array, edges one-sided."""
    return horn_slope(np.pad(elevation.astype(np.float32), 1, mode="edge"), top_latitude)


def padded_tile(directory, available, tile_column, tile_row):
    """A DEM tile with a one-cell border from its neighbours, and its top latitude.

    Where a neighbour is not published (open sea), the border repeats the
    tile's own edge cells.
    """
    directory = Path(directory)
    with rasterio.open(directory / f"{tile_name(tile_column, tile_row)}.tif") as dataset:
        elevation = dataset.read(1)
        top = dataset.transform.f + HALF
    rows, columns = elevation.shape
    z = np.pad(elevation.astype(np.float32), 1, mode="edge")
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if (dr, dc) == (0, 0):
                continue
            name = tile_name((tile_column + dc) % 360, tile_row + dr)
            if name not in available:
                continue
            with rasterio.open(directory / f"{name}.tif") as dataset:
                if (dataset.height, dataset.width) != (rows, columns):
                    continue
                row = {-1: rows - 1, 0: 0, 1: 0}[dr]
                column = {-1: columns - 1, 0: 0, 1: 0}[dc]
                height = rows if dr == 0 else 1
                width = columns if dc == 0 else 1
                block = dataset.read(1, window=Window(column, row, width, height))
            target_rows = {-1: slice(0, 1), 0: slice(1, rows + 1), 1: slice(rows + 1, rows + 2)}[dr]
            target_columns = {-1: slice(0, 1), 0: slice(1, columns + 1), 1: slice(columns + 1, columns + 2)}[dc]
            z[target_rows, target_columns] = block
    return z, top


class Tiles:
    """Elevation and slope arrays by tile, loaded on demand, a few kept."""

    def __init__(self, dem_directory, slope_directory, available, keep=6):
        self.dem_directory = Path(dem_directory)
        self.slope_directory = Path(slope_directory)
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
            with rasterio.open(self.dem_directory / f"{name}.tif") as dataset:
                elevation = dataset.read(1)
            with rasterio.open(self.slope_directory / f"{slope_name(name)}.tif") as dataset:
                stored = dataset.read(1)
            slope = np.where(stored == SLOPE_NODATA, np.nan, stored * np.float32(SLOPE_SCALE))
            value = (elevation, slope.astype(np.float32))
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


def along_road_grade(edge, piece_length, piece_elevation, start_elevation, end_elevation, count):
    """Per edge, the 95th percentile and maximum absolute grade (%) over
    GRADE_WINDOW_M windows every GRADE_STEP_M along the edge.

    ``edge`` (sorted) gives each piece's edge (0..count-1), in order along
    the edge; ``piece_length`` its length (m) and ``piece_elevation`` the
    elevation at its midpoint. The profile runs from the start elevation at
    0 through the piece midpoints to the end elevation at the edge's length;
    missing piece elevations are skipped. Edges under GRADE_MIN_LENGTH_M or
    without both end elevations get NaN.
    """
    p95 = np.full(count, np.nan)
    maximum = np.full(count, np.nan)
    total = np.bincount(edge, weights=piece_length, minlength=count)
    ok = np.isfinite(start_elevation) & np.isfinite(end_elevation) & (total >= GRADE_MIN_LENGTH_M)
    if not ok.any():
        return p95, maximum
    # Each edge on its own stretch of one axis, with a gap between edges, so
    # one np.interp serves all of them.
    origin = np.concatenate([[0.0], np.cumsum(total + 10 * GRADE_WINDOW_M)[:-1]])
    before_edge = np.cumsum(total) - total
    within = np.cumsum(piece_length) - piece_length - before_edge[edge]
    keep = ok[edge] & np.isfinite(piece_elevation)
    ends = np.flatnonzero(ok)
    x = np.concatenate([origin[ends], origin[edge[keep]] + within[keep] + piece_length[keep] / 2,
                        origin[ends] + total[ends]])
    z = np.concatenate([start_elevation[ends], piece_elevation[keep], end_elevation[ends]])
    order = np.argsort(x, kind="stable")
    x, z = x[order], z[order]

    window = np.minimum(GRADE_WINDOW_M, total[ends])
    steps = np.floor((total[ends] - window) / GRADE_STEP_M).astype(np.int64) + 1
    sizes = steps + 1  # plus a last window ending at the edge's end
    group = np.repeat(ends, sizes)
    k = np.arange(sizes.sum()) - np.repeat(np.cumsum(sizes) - sizes, sizes)
    last = k == np.repeat(steps, sizes)
    w = np.repeat(window, sizes)
    start = np.where(last, total[group] - w, k * GRADE_STEP_M)
    base = origin[group] + start
    grade = 100 * np.abs(np.interp(base + w, x, z) - np.interp(base, x, z)) / w
    _, p95, maximum = weighted_stats(group, np.ones(len(grade)), grade, count)
    return p95, maximum


def roadside_cells(edge, column, row, radius=ROADSIDE_RADIUS):
    """The cells beside each edge: within ``radius`` cells of a cell the
    edge crosses, but not crossed by it; once per edge.

    Returns (edge, column, row) arrays.
    """
    key_edge = np.int64(WIDTH) * HEIGHT
    edge, column, row = (np.asarray(a, dtype=np.int64) for a in (edge, column, row))
    line = np.unique(edge * key_edge + column * HEIGHT + row)
    offsets = np.arange(-radius, radius + 1)
    dc, dr = (a.ravel() for a in np.meshgrid(offsets, offsets))
    keys = np.unique(
        (edge[:, None] * key_edge + (column[:, None] + dc) * HEIGHT + (row[:, None] + dr)).ravel()
    )
    keys = keys[~np.isin(keys, line, assume_unique=True)]
    rest = keys % key_edge
    return keys // key_edge, rest // HEIGHT, rest % HEIGHT
