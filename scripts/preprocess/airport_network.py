"""Build the initial airport network from World Bank and curated selections."""

import json
from pathlib import Path

import click
import country_converter as coco
import geopandas as gpd
import pandas as pd
from shapely.geometry import LineString

from aftdb import ids
from aftdb.boundaries import assign_iso3, in_scope_parts
from aftdb.ids import prefixed
from aftdb.io import write_layer


@click.command()
@click.option("--locations", required=True, type=click.Path(exists=True))
@click.option("--flows", required=True, type=click.Path(exists=True))
@click.option("--ourairports", required=True, type=click.Path(exists=True))
@click.option("--legacy-edits", type=click.Path(exists=True))
@click.option("--scope", "scope_path", required=True, type=click.Path(exists=True))
@click.option("--boundaries", required=True, type=click.Path(exists=True))
@click.option("--output-network", required=True, help="GeoPackage or {layer} GeoParquet template")
def main(locations, flows, ourairports, legacy_edits, scope_path, boundaries, output_network):
    """Keep World Bank routes between airports in African countries/territories.

    Classify the source country labels using country_converter. Prefer matching
    OurAirports coordinates and names; retain World Bank coordinates when a
    match is unavailable. No historical finished network is a build input.
    """
    table = pd.read_csv(locations).dropna(
        subset=["Orig", "Airport1Longitude", "Airport1Latitude"]
    )
    table = table.drop_duplicates("Orig").sort_values("Orig").reset_index(drop=True)
    converter = coco.CountryConverter()
    country_names = table["Country Name"].dropna().unique()
    continents = {
        name: converter.convert(name, to="continent") for name in country_names
    }
    # African countries, plus the island parts filed under European countries
    # (Canaries, Madeira) listed in africa_scope.json.
    parts = in_scope_parts(
        gpd.GeoSeries(
            gpd.points_from_xy(table.Airport1Longitude, table.Airport1Latitude), crs=4326
        ),
        scope_path,
    )
    table = table.loc[(table["Country Name"].map(continents) == "Africa") | parts].copy()
    table["country"] = table["Country Name"]
    table["iso3"] = None
    nodes = gpd.GeoDataFrame(
        table.rename(columns={"Name": "name"}),
        geometry=gpd.points_from_xy(table.Airport1Longitude, table.Airport1Latitude),
        crs=4326,
    )
    reference = gpd.read_file(ourairports).to_crs(4326).dropna(subset=["iata_code"])
    reference["closed"] = reference["type"].eq("closed")
    reference = (
        reference.sort_values(["closed", "id"])
        .drop_duplicates("iata_code")
        .set_index("iata_code")
    )
    matched_geometry = nodes.Orig.map(reference.geometry)
    matched = matched_geometry.notna()
    nodes.loc[matched, "geometry"] = matched_geometry.loc[matched]
    nodes["name"] = nodes.Orig.map(reference["name"]).fillna(nodes["name"])
    nodes["id"] = prefixed(ids.AIRPORT, nodes.Orig)
    nodes["infra"] = "airport"
    nodes = gpd.GeoDataFrame(
        nodes[
            ["id", "name", "infra", "country", "iso3", "Orig", "TotalSeats", "geometry"]
        ],
        geometry="geometry",
        crs=4326,
    )
    if legacy_edits:
        additions = json.loads(Path(legacy_edits).read_text())["add_airports"]
        for addition in additions:
            code = addition["iata_code"]
            if code in set(nodes.Orig):
                continue
            if code not in reference.index or reference.loc[code, "closed"]:
                raise click.ClickException(
                    f"Curated airport {code} has no active OurAirports match"
                )
            row = reference.loc[code]
            nodes = gpd.GeoDataFrame(
                pd.concat(
                    [
                        nodes,
                        gpd.GeoDataFrame(
                            [
                                {
                                    "id": f"{ids.AIRPORT}{code}",
                                    "name": row["name"],
                                    "infra": "airport",
                                    "country": addition["country"],
                                    "iso3": addition["iso3"],
                                    "Orig": code,
                                    "TotalSeats": None,
                                    "geometry": row.geometry,
                                }
                            ],
                            geometry="geometry",
                            crs=4326,
                        ),
                    ],
                    ignore_index=True,
                ),
                geometry="geometry",
                crs=4326,
            )
            print(
                f"Restored curated airport selection {code}; flight records remain source-derived"
            )
    # Country from the shared boundary layer, at the final airport location.
    codes = assign_iso3(nodes.geometry, boundaries)
    nodes["iso3"] = codes.iso3.to_numpy()
    nodes["country"] = codes.country.to_numpy()
    routes = gpd.read_file(flows).drop_duplicates(["Orig", "Dest"])
    routes = routes.loc[
        routes.Orig.isin(nodes.Orig) & routes.Dest.isin(nodes.Orig)
    ].copy()
    lookup = nodes.set_index("Orig")
    routes["id"] = prefixed(ids.AIR_ROUTE, routes.Orig + "_" + routes.Dest)
    routes["name_1"] = routes.Orig.map(lookup["name"])
    routes["name_2"] = routes.Dest.map(lookup["name"])
    routes["from_id"] = routes.Orig.map(lookup.id)
    routes["to_id"] = routes.Dest.map(lookup.id)
    routes["from_iso3"] = routes.Orig.map(lookup.iso3)
    routes["to_iso3"] = routes.Dest.map(lookup.iso3)
    routes["geometry"] = [
        LineString([lookup.geometry.at[a], lookup.geometry.at[b]])
        for a, b in zip(routes.Orig, routes.Dest)
    ]
    edges = routes[
        [
            "id",
            "from_id",
            "to_id",
            "name_1",
            "name_2",
            "Orig",
            "Dest",
            "from_iso3",
            "to_iso3",
            "TotalSeats",
            "geometry",
        ]
    ]
    if nodes.empty or edges.empty:
        raise click.ClickException("No African airport network could be built")
    write_layer(nodes, output_network, "nodes")
    write_layer(edges, output_network, "edges")
    print(
        f"Built {len(nodes)} airport nodes and {len(edges)} directed routes; {int(matched.sum())} coordinates refined with OurAirports"
    )


if __name__ == "__main__":
    main()
