"""Terrain metrics for every road topology edge (aftdb.terrain).

Reads the topology edges one row group at a time, in parallel; within a row
group, edges are processed in batches by the DEM tile of their start point,
so each tile is read about once per row group. Slope comes from the slope
tiles derived once from the DEM (glo30_slope.py). Writes one row per topology
edge, in the topology's row order and row groups: ``id`` and the
aftdb.terrain.COLUMNS (float32).
"""

import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import click
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import shapely
from snail.intersection import split_linestring

from aftdb.terrain import (
    COLUMNS,
    HEIGHT,
    TILE,
    TRANSFORM,
    WIDTH,
    Tiles,
    along_road_grade,
    cells,
    group_range,
    side_slopes,
    weighted_stats,
)

BATCH = 50_000


def segment_lengths(pieces):
    """Approximate lengths (m) of lon/lat linestrings, equirectangular per segment."""
    coords, index = shapely.get_coordinates(pieces, return_index=True)
    same = index[1:] == index[:-1]
    a, b = coords[:-1][same], coords[1:][same]
    phi = np.radians((a[:, 1] + b[:, 1]) / 2)
    dx = (b[:, 0] - a[:, 0]) * 111_320 * np.cos(phi)
    dy = (b[:, 1] - a[:, 1]) * 110_574
    return np.bincount(index[:-1][same], weights=np.hypot(dx, dy), minlength=len(pieces))


def batch_metrics(geometries, lengths, tiles):
    """The terrain columns for one batch of edges."""
    count = len(geometries)
    out = {name: np.full(count, np.nan, dtype=np.float32) for name in COLUMNS}
    splits = [split_linestring(g, WIDTH, HEIGHT, TRANSFORM) for g in geometries]
    sizes = np.fromiter((len(s) for s in splits), dtype=np.int64, count=count)
    pieces = np.array([p for s in splits for p in s], dtype=object)
    del splits
    for end, position in (("start", 0), ("end", -1)):
        point = shapely.get_point(geometries, position)
        column, row = cells(shapely.get_x(point), shapely.get_y(point))
        out[f"terrain_elevation_{end}_m"][:] = tiles.sample(column, row)[0]
    if len(pieces):
        edge = np.repeat(np.arange(count), sizes)
        weight = segment_lengths(pieces)
        middle = shapely.line_interpolate_point(pieces, 0.5, normalized=True)
        column, row = cells(shapely.get_x(middle), shapely.get_y(middle))
        inside = (column >= 0) & (column < WIDTH) & (row >= 0) & (row < HEIGHT)
        edge, weight, column, row = edge[inside], weight[inside], column[inside], row[inside]
        elevation, slope = tiles.sample(column, row)
        elevation = elevation.astype(np.float64)
        mean, p95, maximum = weighted_stats(edge, weight, slope.astype(np.float64), count)
        out["terrain_slope_mean_deg"][:] = mean
        out["terrain_slope_p95_deg"][:] = p95
        out["terrain_slope_max_deg"][:] = maximum
        out["terrain_elevation_range_m"][:] = group_range(edge, elevation, count)
        p95, maximum = along_road_grade(
            edge, weight, elevation, out["terrain_elevation_start_m"].astype(np.float64),
            out["terrain_elevation_end_m"].astype(np.float64), count,
        )
        out["terrain_grade_p95_pct"][:] = p95
        out["terrain_grade_max_pct"][:] = maximum
        ends = [shapely.get_point(pieces[inside], i) for i in (0, -1)]
        left, right = side_slopes(
            tiles, *[(shapely.get_x(p), shapely.get_y(p)) for p in ends],
            (shapely.get_x(middle[inside]), shapely.get_y(middle[inside])),
        )
        for name, value in (("left", left), ("right", right)):
            mean, p95, _ = weighted_stats(edge, weight, value, count)
            _, p05, _ = weighted_stats(edge, weight, -value, count)
            out[f"terrain_roadside_{name}_mean_deg"][:] = mean
            out[f"terrain_roadside_{name}_p05_deg"][:] = -p05
            out[f"terrain_roadside_{name}_p95_deg"][:] = p95
    with np.errstate(invalid="ignore", divide="ignore"):
        gradient = 100 * (out["terrain_elevation_end_m"] - out["terrain_elevation_start_m"]) / lengths
    out["terrain_gradient_pct"][:] = np.where(lengths > 0, gradient, np.nan)
    return out


def process_group(job):
    edges_path, group, dem_dir, slope_dir, available, output = job
    table = pq.ParquetFile(edges_path).read_row_group(group, columns=["id", "length_m", "geometry"])
    geometries = shapely.from_wkb(table["geometry"].to_numpy(zero_copy_only=False))
    lengths = table["length_m"].to_numpy()
    start = shapely.get_point(geometries, 0)
    column, row = cells(shapely.get_x(start), shapely.get_y(start))
    tile = (row // TILE) * 360 + column // TILE
    order = np.argsort(tile, kind="stable")
    tiles = Tiles(dem_dir, slope_dir, available)
    result = {name: np.full(len(table), np.nan, dtype=np.float32) for name in COLUMNS}
    for begin in range(0, len(order), BATCH):
        rows = order[begin:begin + BATCH]
        metrics = batch_metrics(geometries[rows], lengths[rows], tiles)
        for name in COLUMNS:
            result[name][rows] = metrics[name]
    out = pa.table({"id": table["id"], **{name: pa.array(result[name]) for name in COLUMNS}})
    pq.write_table(out, output, compression="zstd")
    covered = np.isfinite(result["terrain_slope_mean_deg"]).mean()
    return group, len(table), covered


@click.command()
@click.option("--edges", required=True, type=click.Path(exists=True), help="Topology edges")
@click.option("--dem-manifest", required=True, type=click.Path(exists=True))
@click.option("--slope-manifest", required=True, type=click.Path(exists=True),
              help="Slope tiles derived from the DEM (glo30_slope.py)")
@click.option("--output", required=True, type=click.Path())
@click.option("--workers", default=8, show_default=True)
def main(edges, dem_manifest, slope_manifest, output, workers):
    manifest = json.loads(Path(dem_manifest).read_text())
    dem_dir = Path(dem_manifest).parent
    slope_dir = str(Path(slope_manifest).parent)
    available = [t["tile"] for t in manifest["tiles"]]
    groups = pq.ParquetFile(edges).num_row_groups
    parts = Path(output).with_suffix(".parts")
    parts.mkdir(parents=True, exist_ok=True)
    jobs = [(edges, g, str(dem_dir), slope_dir, available, str(parts / f"{g:04d}.parquet")) for g in range(groups)]
    # Largest row groups by length first would balance better; groups are
    # similar in row count, so plain order.
    with ProcessPoolExecutor(workers) as pool:
        for group, count, covered in pool.map(process_group, jobs):
            print(f"row group {group + 1}/{groups}: {count:,} edges, "
                  f"{covered:.1%} with slope", flush=True)
    schema = pq.read_schema(parts / "0000.parquet")
    with pq.ParquetWriter(output, schema, compression="zstd") as writer:
        for group in range(groups):
            writer.write_table(pq.read_table(parts / f"{group:04d}.parquet"))
    for part in parts.iterdir():
        part.unlink()
    parts.rmdir()
    total = pq.read_table(output, columns=["terrain_slope_mean_deg"])["terrain_slope_mean_deg"]
    print(f"Wrote terrain metrics for {len(total):,} edges; "
          f"{total.null_count + int(np.isnan(total.to_numpy(zero_copy_only=False)).sum()):,} without slope")


if __name__ == "__main__":
    main()
