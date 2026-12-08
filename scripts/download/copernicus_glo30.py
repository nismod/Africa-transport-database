"""Download every Copernicus GLO-30 DEM tile in a bounding box around Africa.

The tiles are every published 1° tile (``tileList.txt``; tiles over open sea
are not published) whose south-west corner lies in the box: lon west..east-1,
lat south..north-1. Tiles come from the public AWS Open Data bucket
``copernicus-dem-30m`` (COG GeoTIFFs, 1 arcsecond, float32 metres; tile
``N{lat}_00_E{lon}_00`` spans lon-½px … lon+1-½px).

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
import requests

from aftdb.downloads import fetch

BUCKET = "https://copernicus-dem-30m.s3.amazonaws.com"


def tile_name(lon, lat):
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"Copernicus_DSM_COG_10_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00_DEM"


@click.command()
@click.option("--bbox", required=True, help="west,south,east,north in whole degrees")
@click.option("--output-dir", required=True, type=click.Path())
@click.option("--manifest", "manifest_path", required=True, type=click.Path())
@click.option("--workers", default=8, show_default=True)
def main(bbox, output_dir, manifest_path, workers):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    listing = requests.get(f"{BUCKET}/tileList.txt", timeout=60)
    listing.raise_for_status()
    published = set(listing.text.split())
    west, south, east, north = (int(v) for v in bbox.split(","))
    wanted = {tile_name(lon, lat) for lon in range(west, east) for lat in range(south, north)}
    tiles = sorted(wanted & published)
    print(f"{len(wanted):,} tiles in the box; {len(tiles):,} published", flush=True)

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
        "bbox": [west, south, east, north],
        "tiles": records,
    }
    Path(manifest_path).write_text(json.dumps(manifest, indent=1))
    print(f"{len(records):,} tiles, {sum(r['bytes'] for r in records) / 1e9:,.1f} GB")


if __name__ == "__main__":
    main()
