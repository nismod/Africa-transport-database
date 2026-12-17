import json

import click
import geopandas as gpd
from shapely.geometry import box


def scope_geometries(boundaries, scope):
    """Natural Earth geometries inside the database scope, one row per unit.

    Natural Earth files Mauritius, the Seychelles and Saint Helena under
    "Seven seas (open ocean)", and Réunion, Mayotte, the Canaries, Madeira,
    Ceuta and Melilla inside European countries, so selecting on CONTINENT
    alone loses them. ``scope`` lists them explicitly (africa_scope.json).
    """
    whole = boundaries[
        (boundaries["CONTINENT"] == "Africa")
        | boundaries["ADM0_A3"].isin(scope["include_iso3"])
    ][["ADM0_A3", "NAME", "geometry"]]
    parts = []
    for part in scope["include_parts"]:
        source = boundaries[boundaries["ADM0_A3"] == part["source_iso3"]]
        geometry = source.geometry.union_all().intersection(box(*part["bbox"]))
        if geometry.is_empty:
            raise ValueError(f"No {part['source_iso3']} geometry for {part['name']}")
        parts.append(
            {"ADM0_A3": part["iso3"], "NAME": part["name"], "geometry": geometry}
        )
    parts = gpd.GeoDataFrame(parts, geometry="geometry", crs=boundaries.crs)
    return whole, parts


@click.command()
@click.option("--countries", required=True, type=click.Path(exists=True))
@click.option("--scope", "scope_path", required=True, type=click.Path(exists=True))
@click.option("--output-polygon", required=True, type=click.Path())
@click.option("--simplify", default=0.01, show_default=True)
@click.option("--buffer", default=0.05, show_default=True)
def main(countries, scope_path, output_polygon, simplify, buffer):
    """Write the Africa outline used to clip the OSM planet down to size

    Dissolves the Natural Earth outlines in scope into a single polygon. It is
    simplified and buffered because osmium walks every vertex of the clip
    polygon once per node in the planet file, and the full 10m outline is far
    more detail than a continent-sized cut needs.
    """
    boundaries = gpd.read_file(countries)
    with open(scope_path, encoding="utf8") as fh:
        scope = json.load(fh)
    whole, parts = scope_geometries(boundaries, scope)
    if whole.empty:
        raise ValueError(f"No CONTINENT == 'Africa' features in '{countries}'")
    geometries = list(whole.geometry) + list(parts.geometry)
    extent = (
        gpd.GeoSeries(geometries, crs=boundaries.crs)
        .union_all()
        .simplify(simplify)
        .buffer(buffer)
    )
    gpd.GeoDataFrame(geometry=[extent], crs=boundaries.crs).to_file(
        output_polygon, driver="GeoJSON"
    )


if __name__ == "__main__":
    main()
