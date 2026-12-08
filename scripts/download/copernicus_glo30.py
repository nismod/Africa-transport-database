"""Download the Copernicus GLO-30 DEM tiles under the road network.

The tiles needed are those under any segment of any road topology edge: for
each segment, every 1° tile its bounding box touches, kept if the tile exists
(``tileList.txt``; tiles over open sea are not published). Tiles come from the
public AWS Open Data bucket ``copernicus-dem-30m`` (COG GeoTIFFs, 1 arcsecond,
float32 metres; tile ``N{lat}_00_E{lon}_00`` spans lon-½px … lon+1-½px).

Existing tiles listed in the previous manifest with the same size are kept.
The manifest records each tile's file, bytes and SHA-256.

Copernicus DEM © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH
2014-2018, provided under COPERNICUS by the European Union and ESA; all
rights reserved. Free to use with attribution.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import click
import numpy as np
import pyarrow.parquet as pq
import requests
import shapely

from aftdb.downloads import fetch

BUCKET = "https://copernicus-dem-30m.s3.amazonaws.com"
HALF = 0.5 / 3600


def tile_name(lon, lat):
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"Copernicus_DSM_COG_10_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00_DEM"


def tiles_under(edges_path):
    """(lon, lat) of every tile touched by a segment bounding box of any edge."""
    source = pq.ParquetFile(edges_path)
    found = set()
    for group in range(source.num_row_groups):
        wkb = source.read_row_group(group, columns=["geometry"])["geometry"].to_numpy(zero_copy_only=False)
        coords, index = shapely.get_coordinates(shapely.from_wkb(wkb), return_index=True)
        same = index[1:] == index[:-1]
        a, b = coords[:-1][same], coords[1:][same]
        x0 = np.floor(np.minimum(a[:, 0], b[:, 0]) + HALF).astype(int)
        x1 = np.floor(np.maximum(a[:, 0], b[:, 0]) + HALF).astype(int)
        y0 = np.floor(np.minimum(a[:, 1], b[:, 1]) - HALF).astype(int)
        y1 = np.floor(np.maximum(a[:, 1], b[:, 1]) - HALF).astype(int)
        simple = (x0 == x1) & (y0 == y1)
        found.update(zip(x0[simple].tolist(), y0[simple].tolist()))
        for i in np.flatnonzero(~simple):
            for lon in range(x0[i], x1[i] + 1):
                for lat in range(y0[i], y1[i] + 1):
                    found.add((lon, lat))
        print(f"row group {group + 1}/{source.num_row_groups}: {len(found):,} tiles", flush=True)
    return found


@click.command()
@click.option("--road-edges", required=True, type=click.Path(exists=True))
@click.option("--output-dir", required=True, type=click.Path())
@click.option("--manifest", "manifest_path", required=True, type=click.Path())
@click.option("--workers", default=8, show_default=True)
def main(road_edges, output_dir, manifest_path, workers):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    listing = requests.get(f"{BUCKET}/tileList.txt", timeout=60)
    listing.raise_for_status()
    published = set(listing.text.split())
    wanted = sorted({tile_name(lon, lat) for lon, lat in tiles_under(road_edges)})
    tiles = [name for name in wanted if name in published]
    print(f"{len(wanted):,} tiles under the roads; {len(tiles):,} published "
          f"({len(wanted) - len(tiles):,} open sea)", flush=True)

    previous = {}
    if Path(manifest_path).exists():
        previous = {t["tile"]: t for t in json.loads(Path(manifest_path).read_text())["tiles"]}

    session = requests.Session()
    session.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=workers))

    def get(name):
        path = output_dir / f"{name}.tif"
        known = previous.get(name)
        if known and path.exists() and path.stat().st_size == known["bytes"]:
            return known
        record = fetch(f"{BUCKET}/{name}/{name}.tif", path, session=session)
        return {"tile": name, "file": path.name, **record}

    records = []
    with ThreadPoolExecutor(workers) as pool:
        for record in pool.map(get, tiles):
            records.append(record)
            if len(records) % 100 == 0:
                print(f"{len(records):,}/{len(tiles):,} tiles", flush=True)
    manifest = {
        "source": f"{BUCKET} (Copernicus DEM GLO-30, AWS Open Data)",
        "tile_list": f"{BUCKET}/tileList.txt",
        "tiles": records,
        "open_sea_tiles": sorted(set(wanted) - published),
    }
    Path(manifest_path).write_text(json.dumps(manifest, indent=1))
    print(f"{len(records):,} tiles, {sum(r['bytes'] for r in records) / 1e9:,.1f} GB")


if __name__ == "__main__":
    main()
