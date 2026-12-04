"""Extract the v3 authored port access points as a guarded recipe.

v3 moved 92 of its 178 African port points away from the scripted output
(archived global_maritime_network_PROVA_NEW1.gpkg) towards their land side;
the moves are in no build input. This writes them to
manual_edits/port_access_points.json: for each port the scripted source point
(the guard) and the v3 point (the land-side anchor). The build applies an
anchor only to a port whose current point equals the guard, and is used only
for ports without an OSM port area (scripts/preprocess/facility_access.py).
"""

import json
from pathlib import Path

import click
import geopandas as gpd
from pyproj import Geod

GEOD = Geod(ellps="WGS84")


@click.command()
@click.option("--v3", default="data/zenodo/v3/africa_maritime_network.gpkg")
@click.option(
    "--archive",
    default="archive/processed_data/infrastructure/global_maritime_network_PROVA_NEW1.gpkg",
)
@click.option("--output", default="manual_edits/port_access_points.json")
@click.option("--min-move-m", default=1.0)
def main(v3, archive, output, min_move_m):
    published = gpd.read_file(v3, layer="nodes").to_crs(4326)
    published = published[published.infra == "port"]
    scripted = gpd.read_file(archive, layer="nodes").to_crs(4326)
    pairs = published[["id", "name", "iso3", "geometry"]].merge(
        scripted[["id", "geometry"]], on="id", suffixes=("", "_source")
    )
    entries = []
    for row in pairs.itertuples():
        moved = GEOD.inv(
            row.geometry_source.x, row.geometry_source.y, row.geometry.x, row.geometry.y
        )[2]
        if moved < min_move_m:
            continue
        entries.append(
            {
                "v3_id": row.id,
                "name": row.name,
                "iso3": row.iso3,
                "source": [round(row.geometry_source.x, 7), round(row.geometry_source.y, 7)],
                "anchor": [round(row.geometry.x, 7), round(row.geometry.y, 7)],
                "moved_m": round(moved, 1),
            }
        )
    document = {
        "description": __doc__.strip(),
        "match": "A current port matches an entry when its point is within 1 m (geodesic) of `source`.",
        "edit_help": "To re-author a port listed in results/port-anchor-review.csv, set `source` to its current point (source_lon, source_lat in the CSV) and `anchor` to the land-side access point; add a new entry for a port not listed here.",
        "ports": entries,
    }
    Path(output).write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n")
    print(f"Wrote {len(entries)} port access points")


if __name__ == "__main__":
    main()
