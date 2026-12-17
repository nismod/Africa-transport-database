"""Extract airport and port areas from an OpenStreetMap PBF extract.

Airports: ``aeroway`` aerodrome, terminal, apron and hangar areas, and runway,
stopway and taxiway ways. Ports: ``landuse=port|harbour``,
``industrial=port|harbour`` and ``harbour=yes`` areas. Rail stations:
``railway=station`` and ``building=train_station`` areas (for the facility
access maps; kind ``rail_station``). Generic
``landuse=industrial`` is deliberately not used: it would also pick up
refineries and factories next to ports.

The PBF is expected to be pre-filtered to these tags (rules/process.smk).
Areas (closed ways and multipolygon relations) are assembled by pyosmium.
Output: one row per OSM feature with ``osm_id`` (``way/<id>`` or
``relation/<id>``), ``kind``, ``iata``, ``icao``, ``name`` and its geometry
(EPSG:4326).
"""

import click
import geopandas as gpd
import osmium
from osmium.geom import WKBFactory
from shapely import wkb

AREAS = ["aerodrome", "terminal", "apron", "hangar"]
LINES = ["runway", "stopway", "taxiway"]
PORT_TAGS = {
    "landuse": ["port", "harbour"],
    "industrial": ["port", "harbour"],
    "harbour": ["yes"],
}


def kind(tags):
    aeroway = tags.get("aeroway")
    if aeroway in AREAS or aeroway in LINES:
        return aeroway
    for key, values in PORT_TAGS.items():
        if tags.get(key) in values:
            return "port_area"
    if tags.get("railway") == "station" or tags.get("building") == "train_station":
        return "rail_station"
    return None


def single_part(geometry):
    return geometry.geoms[0] if len(geometry.geoms) == 1 else geometry


@click.command()
@click.option("--pbf", required=True, type=click.Path(exists=True))
@click.option("--output", required=True, type=click.Path())
def main(pbf, output):
    factory = WKBFactory()
    rows = []
    for obj in osmium.FileProcessor(pbf).with_locations().with_areas():
        feature = kind(obj.tags)
        if feature is None:
            continue
        try:
            if obj.is_area() and feature not in LINES:
                geometry = single_part(wkb.loads(factory.create_multipolygon(obj), hex=True))
                source = "way" if obj.from_way() else "relation"
                osm_id = f"{source}/{obj.orig_id()}"
            elif obj.is_way() and feature in LINES:
                geometry = wkb.loads(factory.create_linestring(obj), hex=True)
                osm_id = f"way/{obj.id}"
            else:
                continue
        except RuntimeError:
            continue  # Geometry could not be assembled (broken or incomplete).
        rows.append(
            {
                "osm_id": osm_id,
                "kind": feature,
                "iata": obj.tags.get("iata"),
                "icao": obj.tags.get("icao"),
                "name": obj.tags.get("name"),
                "geometry": geometry,
            }
        )
    frame = gpd.GeoDataFrame(rows, geometry="geometry", crs=4326)
    frame.to_parquet(output)
    print(frame.kind.value_counts().to_string())


if __name__ == "__main__":
    main()
