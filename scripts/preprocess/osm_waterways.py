"""Extract river and canal ways from an OpenStreetMap PBF extract.

The PBF is expected to be pre-filtered to ``waterway=river,canal`` ways
(rules/process.smk). Output: one row per way with its navigation tags and
geometry (EPSG:4326). ``iww_rivers`` and ``extract_suez`` select from it.
"""

import click
import geopandas as gpd
import osmium
from osmium.geom import WKBFactory
from shapely import wkb

KEYS = ["waterway", "name", "name:en", "boat", "motorboat", "ship", "CEMT", "tunnel",
        "intermittent"]


@click.command()
@click.option("--pbf", required=True, type=click.Path(exists=True))
@click.option("--output", required=True, type=click.Path())
def main(pbf, output):
    factory = WKBFactory()
    rows = []
    for way in osmium.FileProcessor(pbf, osmium.osm.NODE | osmium.osm.WAY).with_locations():
        if not way.is_way() or way.tags.get("waterway") not in ("river", "canal"):
            continue
        try:
            geometry = wkb.loads(factory.create_linestring(way), hex=True)
        except RuntimeError:
            continue  # Fewer than two located nodes.
        row = {key.replace(":", "_"): way.tags.get(key) for key in KEYS}
        rows.append({"osm_id": way.id, **row, "geometry": geometry})
    frame = gpd.GeoDataFrame(rows, geometry="geometry", crs=4326)
    frame.to_parquet(output)
    print(frame.waterway.value_counts().to_string())


if __name__ == "__main__":
    main()
