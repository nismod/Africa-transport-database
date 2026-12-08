"""Slope tiles derived from the Copernicus GLO-30 DEM tiles (aftdb.terrain).

For every DEM tile in the download manifest, computes Horn slope (degrees)
with a one-cell border from the neighbouring tiles, and writes it as a
GeoTIFF on the DEM tile's grid: uint16 hundredths of a degree (nodata
65535), DEFLATE-compressed, tiled. A slope tile is kept when the manifest
already lists it for the same DEM tile SHA-256 and the same neighbours.

Writes ``manifest.json`` beside the tiles: per tile the DEM tile, its
SHA-256, the published neighbours used, and the slope file.
"""

import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import click
import numpy as np
import rasterio

from aftdb.terrain import (
    SLOPE_NODATA,
    SLOPE_SCALE,
    horn_slope,
    padded_tile,
    slope_name,
    tile_name,
)


def tile_position(name):
    """(tile column, tile row) of a GLO-30 tile name."""
    parts = name.split("_")
    lat = int(parts[4][1:]) * (1 if parts[4][0] == "N" else -1)
    lon = int(parts[6][1:]) * (1 if parts[6][0] == "E" else -1)
    return lon + 180, 90 - lat - 1


def neighbours(name, available):
    column, row = tile_position(name)
    found = []
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            other = tile_name((column + dc) % 360, row + dr)
            if (dr, dc) != (0, 0) and other in available:
                found.append(other)
    return sorted(found)


def make_slope(job):
    name, dem_dir, available, output = job
    z, top = padded_tile(dem_dir, available, *tile_position(name))
    slope = horn_slope(z, top)
    stored = np.where(np.isfinite(slope), np.round(slope / SLOPE_SCALE), SLOPE_NODATA)
    with rasterio.open(Path(dem_dir) / f"{name}.tif") as dem:
        profile = dem.profile
    profile.update(
        driver="GTiff", dtype="uint16", nodata=SLOPE_NODATA, count=1, compress="deflate",
        predictor=2, tiled=True, blockxsize=512, blockysize=512, zlevel=6,
    )
    partial = Path(output).with_suffix(".part.tif")
    with rasterio.open(partial, "w", **profile) as out:
        out.write(stored.astype(np.uint16), 1)
        out.scales = (SLOPE_SCALE,)
        out.units = ("degrees",)
    partial.replace(output)
    return name


@click.command()
@click.option("--dem-manifest", required=True, type=click.Path(exists=True))
@click.option("--output-dir", required=True, type=click.Path())
@click.option("--manifest", "manifest_path", required=True, type=click.Path())
@click.option("--workers", default=8, show_default=True)
def main(dem_manifest, output_dir, manifest_path, workers):
    dem = json.loads(Path(dem_manifest).read_text())
    dem_dir = str(Path(dem_manifest).parent)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    available = {t["tile"] for t in dem["tiles"]}
    sha = {t["tile"]: t["sha256"] for t in dem["tiles"]}
    previous = {}
    if Path(manifest_path).exists():
        previous = {t["tile"]: t for t in json.loads(Path(manifest_path).read_text())["tiles"]}

    records, jobs = [], []
    for name in sorted(available):
        record = {
            "tile": name, "dem_sha256": sha[name], "neighbours": neighbours(name, available),
            "file": f"{slope_name(name)}.tif",
        }
        records.append(record)
        known = previous.get(name)
        if known == record and (output_dir / record["file"]).exists():
            continue
        jobs.append((name, dem_dir, available, str(output_dir / record["file"])))
    print(f"{len(records):,} DEM tiles; {len(jobs):,} slope tiles to compute", flush=True)
    done = 0
    with ProcessPoolExecutor(workers) as pool:
        for _ in pool.map(make_slope, jobs, chunksize=4):
            done += 1
            if done % 100 == 0:
                print(f"{done:,}/{len(jobs):,} slope tiles", flush=True)
    Path(manifest_path).write_text(json.dumps(
        {"dem_manifest": str(dem_manifest), "scale": SLOPE_SCALE, "nodata": SLOPE_NODATA,
         "units": "degrees", "method": "Horn, per-row cell size, neighbour borders",
         "tiles": records},
        indent=1,
    ))
    total = sum((output_dir / r["file"]).stat().st_size for r in records)
    print(f"{len(records):,} slope tiles, {total / 1e9:,.1f} GB")


if __name__ == "__main__":
    main()
