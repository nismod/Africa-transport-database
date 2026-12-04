"""Build the country boundaries every mode uses for ISO3 attribution.

Priority: the USGS Africa ADM0 layer (AFRICA_ADM0, which keeps Western Sahara
whole and has Réunion), then the scope parts of other countries that need
their own code (e.g. Mayotte), then Natural Earth for every other country
near Africa (Spain incl. the Canaries, Ceuta and Melilla; Portugal incl.
Madeira; Saint Helena; Israel/Palestine on the Sinai border). African codes
are only ever taken from the USGS layer, so Natural Earth's de facto Morocco
polygon never labels Western Sahara.

Output columns keep the USGS names (``Country``, ``DsgAttr03``) for
``aftdb.utils.add_iso_code`` and add ``ADM0_A3`` for ``osm_road_network.py``.
"""

import json

import click
import geopandas as gpd
import pandas as pd
from shapely.geometry import box

# Natural Earth codes that differ from ISO 3166-1 alpha-3.
CORRECTIONS = {"SDS": "SSD", "SAH": "ESH", "SOL": "SOM", "PSX": "PSE", "KOS": "XKX"}
NEAR_AFRICA = box(-40, -60, 80, 45)


@click.command()
@click.option("--africa-adm0", required=True, type=click.Path(exists=True))
@click.option("--countries", required=True, type=click.Path(exists=True))
@click.option("--scope", "scope_path", required=True, type=click.Path(exists=True))
@click.option("--output", required=True, type=click.Path())
def main(africa_adm0, countries, scope_path, output):
    with open(scope_path, encoding="utf8") as fh:
        scope = json.load(fh)
    usgs = gpd.read_file(africa_adm0).to_crs(4326)[["Country", "DsgAttr03", "geometry"]]
    ne = gpd.read_file(countries).to_crs(4326)
    ne["ADM0_A3"] = ne["ADM0_A3"].replace(CORRECTIONS)
    ne = ne[ne.intersects(NEAR_AFRICA)]
    covered = usgs.geometry.union_all()
    african = set(usgs.DsgAttr03)

    overrides = []
    for part in scope["include_parts"]:
        if part["iso3"] == part["source_iso3"] or part["iso3"] in african:
            continue
        source = ne[ne.ADM0_A3 == part["source_iso3"]].geometry.union_all()
        geometry = source.intersection(box(*part["bbox"])).difference(covered)
        if geometry.is_empty:
            raise ValueError(f"No uncovered geometry for scope part {part['name']}")
        overrides.append(
            {"Country": part["name"], "DsgAttr03": part["iso3"], "geometry": geometry}
        )
        covered = covered.union(geometry)
    overrides = gpd.GeoDataFrame(overrides, geometry="geometry", crs=4326)

    others = ne[~ne.ADM0_A3.isin(african)].copy()
    others["geometry"] = others.geometry.difference(covered)
    others = others[~others.geometry.is_empty]
    others = others.rename(columns={"NAME": "Country", "ADM0_A3": "DsgAttr03"})[
        ["Country", "DsgAttr03", "geometry"]
    ]

    boundaries = gpd.GeoDataFrame(
        pd.concat([usgs, overrides, others], ignore_index=True),
        geometry="geometry",
        crs=4326,
    )
    boundaries["ADM0_A3"] = boundaries["DsgAttr03"]
    boundaries.to_file(output, driver="GPKG")
    print(
        f"Wrote {len(usgs)} USGS, {len(overrides)} scope and {len(others)} "
        "Natural Earth boundaries"
    )


if __name__ == "__main__":
    main()
