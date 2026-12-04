"""Extract airport and port areas from an OpenStreetMap PBF extract.

Airports: ``aeroway`` aerodrome, terminal, apron and hangar areas, and runway,
stopway and taxiway ways. Ports: ``landuse=port|harbour``,
``industrial=port|harbour`` and ``harbour=yes`` areas. Generic
``landuse=industrial`` is deliberately not used: it would also pick up
refineries and factories next to ports.

The PBF is expected to be pre-filtered to these tags (rules/process.smk) so
the conversion is quick. Output: one row per OSM feature with ``kind``,
``iata``, ``icao``, ``name`` and its geometry (EPSG:4326).
"""

import click
import geopandas as gpd
import quackosm as qo

AEROWAY = ["aerodrome", "terminal", "apron", "hangar", "runway", "stopway", "taxiway"]
PORT_TAGS = {
    "landuse": ["port", "harbour"],
    "industrial": ["port", "harbour"],
    "harbour": ["yes"],
}


def kind(tags):
    aeroway = tags.get("aeroway")
    if aeroway in AEROWAY:
        return aeroway
    for key, values in PORT_TAGS.items():
        if tags.get(key) in values:
            return "port_area"
    return None


@click.command()
@click.option("--pbf", required=True, type=click.Path(exists=True))
@click.option("--output", required=True, type=click.Path())
def main(pbf, output):
    frame = qo.convert_pbf_to_geodataframe(
        pbf,
        tags_filter={"aeroway": AEROWAY, **PORT_TAGS},
        keep_all_tags=True,
        explode_tags=False,
        verbosity_mode="silent",
    )
    frame = frame.reset_index()
    tags = frame["tags"]
    frame["kind"] = tags.map(kind)
    for key in ("iata", "icao", "name"):
        frame[key] = tags.map(lambda t, key=key: t.get(key))
    frame = frame[frame.kind.notna()]
    # Port areas and airport areas must be polygons; points are dropped.
    areas = frame.kind.isin(["aerodrome", "terminal", "apron", "hangar", "port_area"])
    polygonal = frame.geometry.geom_type.isin(["Polygon", "MultiPolygon"])
    ways = frame.kind.isin(["runway", "stopway", "taxiway"])
    frame = frame[(areas & polygonal) | (ways & ~frame.geometry.geom_type.eq("Point"))]
    frame = gpd.GeoDataFrame(
        frame[["feature_id", "kind", "iata", "icao", "name", "geometry"]],
        geometry="geometry",
        crs=4326,
    ).rename(columns={"feature_id": "osm_id"})
    frame.to_parquet(output)
    print(frame.kind.value_counts().to_string())


if __name__ == "__main__":
    main()
