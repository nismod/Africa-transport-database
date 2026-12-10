"""Build the package METADATA.xlsx from the tracked reference workbook.

The reference workbook (METADATA.xlsx in the repository, as published in v3)
is corrected and extended here, so every change is reviewable as code:

- text corrections (typos, stale ID patterns, length conventions);
- rows for columns added since v3;
- sheets: Version (generated at package time), Scope and methods, Costs,
  Known limitations.

``tools/validate_package.py`` fails when a shipped column is missing from the
dictionary.
"""

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import click
import openpyxl
from openpyxl.styles import Font

# Exact cell text -> replacement, in the edges and nodes sheets.
CORRECTIONS = {
    "iwwe/raile/africa-lates/maritimeroute/airporte_[0/…/n]": (
        "iwwe_<n> / raile_<n> / road_e<osm> / maritimeroute_<n> / "
        "airroute_<ORIG>_<DEST> / intermodale_<n>"
    ),
    "iwwn/railn/africa-lates/port/airportn_[0/…/n]": (
        "iwwn_<n> / railn_<n> / road_n<osm> / port_<n> | maritime_<n> | fso<n> / "
        "airport_<IATA>"
    ),
    "iwwn/railn/node/africa-latest/airportn_[0/…/n]": (
        "iwwn_<n> / railn_<n> / road_n<osm> / port_<n> | maritime_<n> | fso<n> / "
        "airport_<IATA>. Generated IDs (port_<n>, iwwn_<n>) are not stable across "
        "builds: do not join builds on ID."
    ),
    "length(/distance)_m (/km)": "length_m",
    "length of the edge in meters (/km)": (
        "WGS84 geodesic length of the edge geometry in metres (maritime: "
        "distance_km, geodesic kilometres). v3 used World Mercator lengths, which "
        "overstate length by up to 18% at 32 degrees latitude."
    ),
    "abandoned/disuse/construction/open/planned/razed/rehabilitation/unknown": (
        "abandoned/disused/construction/open/planned/proposed/razed/"
        "rehabilitation/unknown"
    ),
    "primary/secondary/contruction/living street/motorway/…": (
        "motorway/trunk/primary/secondary/tertiary (and lower classes on access "
        "paths: unclassified/residential/service/track/…)"
    ),
    "Rails": "Railways",
    "maritime/port": "maritime/port/oil terminal",
    "total number of cointainer vessels": "total number of container vessels",
    "total volume capacity of cointainer vessels (metric tons)": (
        "total volume capacity of container vessels (metric tons)"
    ),
    "turnaround time of cointainer vessels (in hours)": (
        "turnaround time of container vessels (in hours)"
    ),
    "turnaround timeof tanker vessels (in hours)": (
        "turnaround time of tanker vessels (in hours)"
    ),
}

COST_STATS = "min/median/max"
ADDED_EDGES = [
    ("IWW", "from_waterbody", "water body name", "water body of the initial point"),
    ("IWW", "to_waterbody", "water body name", "water body of the final point"),
    ("Roads", "access_for", "facility IDs separated by '/'",
     "airports/ports whose OSM-area access path added this edge to the network"),
    ("Roads", "layer", "core/minor",
     "partition of the road datasets africa_roads_edges/ and africa_roads_nodes/"),
    ("Roads", "surface_source", "OSM surface tag/Planet 2024/class default",
     "what set paved, material and asset_type"),
    ("Roads", "planet_surface_2024", "paved/unpaved/unknown",
     "HeiGIT Planet Road Surface 2024 class of the OSM way (motorway-secondary only)"),
    ("Roads", "planet_surface_2020", "paved/unpaved/unknown",
     "HeiGIT Planet Road Surface 2020 class of the OSM way"),
    ("Roads", "planet_width_class", "1/2/3", "HeiGIT Planet road width class (3 widest)"),
    ("Roads", "terrain_elevation_start_m", "number (m)", "GLO-30 elevation at the from end"),
    ("Roads", "terrain_elevation_end_m", "number (m)", "GLO-30 elevation at the to end"),
    ("Roads", "terrain_elevation_range_m", "number (m)",
     "highest minus lowest GLO-30 cell elevation under the edge"),
    ("Roads", "terrain_gradient_pct", "number (%)",
     "100 x (end - start elevation) / length_m; noisy on edges under ~100 m"),
    ("Roads", "terrain_slope_mean_deg", "number (degrees)",
     "length-weighted mean GLO-30 terrain slope under the edge"),
    ("Roads", "terrain_slope_p95_deg", "number (degrees)",
     "length-weighted 95th percentile of terrain slope under the edge"),
    ("Roads", "terrain_slope_max_deg", "number (degrees)", "maximum terrain slope under the edge"),
    ("Roads", "terrain_grade_p95_pct", "number (%)",
     "95th percentile of absolute along-road grade over 150 m windows every 50 m "
     "(whole edge if shorter); null under 50 m"),
    ("Roads", "terrain_grade_max_pct", "number (%)",
     "maximum absolute along-road grade over 150 m windows; null under 50 m"),
    ("Roads", "terrain_roadside_left_mean_deg", "number (degrees)",
     "length-weighted mean slope of the ground on the road's left (facing from from_id to "
     "to_id), at right angles to the road from the road to 50 m out; positive where it rises "
     "away from the road, negative where it falls away"),
    ("Roads", "terrain_roadside_left_p05_deg", "number (degrees)",
     "length-weighted 5th percentile of the left-side slope at right angles to the road "
     "(the steepest falls)"),
    ("Roads", "terrain_roadside_left_p95_deg", "number (degrees)",
     "length-weighted 95th percentile of the left-side slope at right angles to the road "
     "(the steepest rises)"),
    ("Roads", "terrain_roadside_right_mean_deg", "number (degrees)",
     "length-weighted mean slope of the ground on the road's right (facing from from_id to "
     "to_id), at right angles to the road from the road to 50 m out; positive where it rises "
     "away from the road, negative where it falls away"),
    ("Roads", "terrain_roadside_right_p05_deg", "number (degrees)",
     "length-weighted 5th percentile of the right-side slope at right angles to the road "
     "(the steepest falls)"),
    ("Roads", "terrain_roadside_right_p95_deg", "number (degrees)",
     "length-weighted 95th percentile of the right-side slope at right angles to the road "
     "(the steepest rises)"),
    *[
        ("Roads", f"{kind}_{stat}_usd", "number (USD, 2025 prices)", text)
        for kind, text in (
            ("replacement", "construction cost of the edge, every km (cost method sheet)"),
            ("upgrade", "construction cost if unpaved, 0 if paved (cost method sheet)"),
            ("maintenance", "discounted 2026-2050 O&M and 4-yearly reconstruction"),
        )
        for stat in COST_STATS.split("/")
    ],
    ("Maritime", "distance_km", "number", "WGS84 geodesic length of the route in km"),
    ("IWW", "from_iso_a3", "ISO 3166 Alpha-3 code", "country of the initial point (IWW name for from_iso3)"),
    ("IWW", "to_iso_a3", "ISO 3166 Alpha-3 code", "country of the final point (IWW name for to_iso3)"),
    ("Multimodal", "access", "osm_area/nearest/authored/recipe",
     "how a facility-road link was found: OSM-area access road, nearest road, or v3 port access point"),
    ("Multimodal", "osm_way_id", "number", "OSM way of the access road (facility-road links)"),
]

# africa_airport_ourairport.gpkg ships the OurAirports airports.csv columns.
OURAIRPORTS = [
    ("ident", "OurAirports identifier (usually the ICAO or GPS code)"),
    ("type", "large_airport/medium_airport/small_airport/heliport/seaplane_base/closed"),
    ("latitude_deg", "latitude in decimal degrees"),
    ("longitude_deg", "longitude in decimal degrees"),
    ("elevation_ft", "elevation in feet"),
    ("continent", "continent code"),
    ("iso_country", "ISO 3166-1 alpha-2 country code"),
    ("iso_region", "ISO 3166-2 region code"),
    ("municipality", "served municipality"),
    ("scheduled_service", "yes/no: scheduled airline service"),
    ("icao_code", "ICAO code"),
    ("gps_code", "GPS code"),
    ("local_code", "local code"),
    ("home_link", "airport web page"),
    ("wikipedia_link", "Wikipedia page"),
    ("keywords", "search keywords"),
]

COST_TABLES = [
    ("both", "length_km", "km of edges in the group (geodesic)"),
    ("both", "price_year", "price year of every *_usd column (2025)"),
    ("africa_corridors_costs.csv", "corridor_name", "road corridor"),
    ("africa_corridors_costs.csv", "status", "provisional: cost tables awaiting source references"),
    ("africa_rails_costs.csv", "line", "railway line"),
    ("africa_rails_costs.csv", "status", "status of the line"),
    ("africa_rails_costs.csv", "status_note", "provisional: cost tables awaiting source references"),
    *[
        (table, f"{kind}_{stat}_usd", text)
        for table, kind, text in (
            ("both", "replacement", "construction cost of every km"),
            ("africa_corridors_costs.csv", "upgrade", "construction cost of unpaved km"),
            ("africa_rails_costs.csv", "investment", "construction cost of lines with a priced status"),
            ("both", "maintenance", "discounted O&M 2026-2050 (roads: + 4-yearly reconstruction)"),
        )
        for stat in ("min", "median", "max")
    ],
]
ADDED_NODES = [
    ("Railways", "name_arabic", "point name", "name of the point in Arabic, if available"),
    ("Maritime", "industry_top1", "industry name", "largest industry served (PortWatch)"),
    ("Maritime", "industry_top2", "industry name", "second industry served (PortWatch)"),
    ("Maritime", "industry_top3", "industry name", "third industry served (PortWatch)"),
    *[
        ("Maritime", f"call_{kind}", "number", f"average annual {kind} port calls 2019-2024 (PortWatch)")
        for kind in ("container", "drybulk", "generalcargo", "roro", "tanker")
    ],
    ("Maritime", "infra = oil terminal", "PortWatch fso<n>",
     "offshore oil-loading buoys: sea links only, no land transfers"),
    ("Airport", "source_lon", "number", "longitude in the source (World Bank/OurAirports)"),
    ("Airport", "source_lat", "number", "latitude in the source (World Bank/OurAirports)"),
    ("Airport", "anchor_source", "terminal/aerodrome/source",
     "where the airport point was placed: OSM terminal, OSM aerodrome, or the source point"),
]

SCOPE_AND_METHODS = [
    ("Scope", "Natural Earth 10m countries with CONTINENT == Africa, plus Mauritius, "
     "Seychelles, Saint Helena/Ascension/Tristan da Cunha, Réunion, Mayotte, the "
     "Canary Islands, Madeira, Ceuta and Melilla (africa_scope.json). v3 roads "
     "omitted none of these; the 2026-11-23 rebuild omitted the islands."),
    ("Country attribution", "Every mode uses one boundary layer: USGS Africa ADM0 "
     "(Western Sahara whole), Mayotte as MYT, then Natural Earth for non-African "
     "countries. ISO3 codes, e.g. ESP for the Canaries, PRT for Madeira."),
    ("Roads", "Core layer (africa_roads_network.gpkg, and layer=core of the road "
     "datasets): OSM motorway, trunk, primary, secondary and tertiary roads (incl. "
     "link roads); the whole OSM road network of Cabo Verde, Sao Tome and Principe, "
     "Comoros, Mauritius, Seychelles, Saint Helena/Ascension/Tristan da Cunha, "
     "Reunion, Mayotte, the Canary Islands and Madeira; the shortest path from each "
     "city, port, airport and rail station to those roads; access paths to "
     "airports/ports; and corridor routes (all six corridor workbooks routed on the "
     "full topology, lower classes penalised)."),
    ("Roads: minor layer", "africa_roads_edges/ and africa_roads_nodes/ are GeoParquet "
     "datasets partitioned on layer=core|minor. minor holds every other edge and node "
     "of the OSM road topology (13 highway classes and their links; no footways or "
     "paths), in the same columns as core, with component, corridor_name, access_for "
     "and the cost columns null. Core and minor share no edge or node; appending "
     "minor to core gives the full routable network with no further joins. Filter "
     "with from_iso3/to_iso3 (edges) or iso3 (nodes)."),
    ("Roads: surface", "paved, material and asset_type come from the OSM surface tag: "
     "HeiGIT's paved grouping (asphalt, concrete, paving_stones, sett, cobblestone, "
     "chipseal, ...) is paved, other values unpaved; 'unpaved' is material gravel; "
     "other values are kept as the material. Without a tag, HeiGIT Planet Road Surface 2024 "
     "(PlanetScope imagery, motorway to secondary roads) sets paved (asphalt) or "
     "unpaved (gravel) where it classifies the way; otherwise motorway, trunk and "
     "primary are paved (surface_source). "
     "lanes: the lanes tag, else 2 (motorway/trunk/primary) or 1; over 8 is treated "
     "as a tagging error and set to the default."),
    ("Roads: terrain", "Copernicus GLO-30 DEM (1 arcsecond surface model). Each edge "
     "is split at DEM cells (nismod-snail); each piece takes its cell's slope (Horn, "
     "derived once per 1-degree tile with neighbouring-tile borders, 0.01 degree "
     "steps) and elevation, weighted by length. Elevations at the ends "
     "are their cells' values. Copernicus DEM (c) DLR e.V. 2010-2014 and (c) Airbus "
     "Defence and Space GmbH 2014-2018, provided under COPERNICUS by the EU and ESA."),
    ("Railways", "Pinned trg-rail base network plus project lines; Isaka-Kigali-"
     "Gitega, East Africa SGR, Togo, Kinshasa-Ilebo and Tanzania SGR geometries are "
     "recovered from the v3 legacy network; authored deletions, status edits and "
     "connectors are in manual_edits/authored_edits.json. Recovered historical "
     "authorship, not independent verification."),
    ("Airports", "World Bank 2023 locations and flows; OurAirports names and "
     "coordinates by IATA (closed airports excluded); airports placed on their OSM "
     "terminal (source coordinates kept). Operating status not verified; no "
     "flights invented."),
    ("Ports", "Verschuur et al. global ports network merged with IMF PortWatch "
     "(3 km geodesic nearest join); PortWatch FSOs kept as oil terminals."),
    ("Multimodal links", "Airports, ports and IWW facilities: one link per OSM road "
     "crossing the facility's OSM area boundary (if none, per road within 250 m), else the nearest road "
     "within 3 km; v3 authored port access points where a port has no OSM area. "
     "Rail: nearest station within 3 km. Lengths geodesic."),
    ("Lengths", "All length_m and distance_km are WGS84 geodesic. All layers are "
     "EPSG:4326."),
]

COSTS = [
    ("Files", "africa_corridors_costs.csv (per corridor; an edge shared by several "
     "corridors counts once in each), africa_rails_costs.csv (per line and status), "
     "and cost columns on every core road edge (null on the minor layer: the cost "
     "workbooks have no rates for classes below tertiary)."),
    ("Status", "PROVISIONAL: the cost workbooks cite sources only by codes 1-5."),
    ("Prices", "USD at 2025 prices, escalated with the US BEA GDP implicit price "
     "deflator (FRED A191RD3A086NBEA): 2020->2025 x1.223, 2010->2025 x1.438. "
     "v3 used uncited factors 1.37 and 1.8."),
    ("Roads: replacement_*", "construction rate of the road class (USD/km/lane, "
     "2020) x lanes x km, on every km."),
    ("Roads: upgrade_*", "sheet Roads_Costs: construction on unpaved km only; paved "
     "km cost 0."),
    ("Roads: maintenance_*", "O&M 35,000 USD/km/lane (2010) every year 2026-2050 plus "
     "Reconstruction/Upgrade 200,000 USD/km/lane (2010) every 4 years, discounted at "
     "2% to 2025 (factors 19.52 and 4.59); one rate for all classes (no per-class "
     "O&M in the workbook)."),
    ("Railways: replacement_*", "construction 3.75 M USD/km (2020) on every km; "
     "the 2010 4.5 M USD/km row is not used."),
    ("Railways: investment_*", "construction on lines with status construction, "
     "planned, proposed or rehabilitation; 0 otherwise. Capital counted once (v3 "
     "multiplied capital by the discount-factor sum, ~5.5x)."),
    ("Railways: maintenance_*", "O&M 40,000 USD/km (2010) every year 2026-2050, "
     "discounted at 2%."),
    ("Columns", "<kind>_<min|median|max>_usd; length_km; price_year; status / "
     "status_note (provisional)."),
]

LIMITATIONS = [
    "Rail project geometries for East Africa are recovered v3 editions; the staged "
    "Dar_es and eastafrica_rail files are newer, different editions (see rail review).",
    "Remaining rail gaps between project line pieces are listed in "
    "results/rail-connectivity-gaps.csv for authoring.",
    "Ports without an OSM port area whose source point moved are listed in "
    "results/port-anchor-review.csv.",
    "Airport operating status is not verified.",
    "IWW port snapping (6 km) and source-harmonisation port matches still use "
    "projected (World Mercator) tolerances.",
    "Cost tables are provisional (see Costs).",
]


def git(*args):
    try:
        return subprocess.check_output(["git", *args], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def replace_text(workbook):
    for sheet in workbook:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.strip() in CORRECTIONS:
                    cell.value = CORRECTIONS[cell.value.strip()]
                elif isinstance(cell.value, str) and cell.value == "paved ":
                    cell.value = "paved"


def append_rows(sheet, rows):
    sheet.append([])
    sheet.append(["Added since v3"])
    sheet.cell(sheet.max_row, 1).font = Font(bold=True)
    sheet.append(["Dataset Name", "Column Name", "Structure", "Content"])
    for row in rows:
        sheet.append(list(row))


def add_sheet(workbook, title, rows, header=("Topic", "Description")):
    sheet = workbook.create_sheet(title)
    sheet.append(list(header))
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in rows:
        sheet.append(list(row) if isinstance(row, tuple) else [row])
    sheet.column_dimensions["A"].width = 28
    sheet.column_dimensions["B"].width = 120
    return sheet


@click.command()
@click.option("--reference", required=True, type=click.Path(exists=True))
@click.option("--config", "config_path", required=True, type=click.Path(exists=True))
@click.option("--cost-parameters", required=True, type=click.Path(exists=True))
@click.option("--osm-snapshot", required=True)
@click.option("--output", required=True, type=click.Path())
def main(reference, config_path, cost_parameters, osm_snapshot, output):
    workbook = openpyxl.load_workbook(reference)
    replace_text(workbook)
    append_rows(workbook["edges"], ADDED_EDGES)
    append_rows(workbook["nodes"], ADDED_NODES)
    parameters = json.loads(Path(cost_parameters).read_text())
    snkit = "unknown"
    pyproject = Path("pyproject.toml").read_text()
    if "snkit.git@" in pyproject:
        snkit = pyproject.split("snkit.git@")[1][:7]
    dirty = git("status", "--porcelain", "--untracked-files=no")
    version = [
        ("Build date (UTC)", datetime.now(UTC).strftime("%Y-%m-%d")),
        ("Build", "Rebuild from configured inputs; not the Zenodo release"),
        ("Baseline", "Zenodo record 17861120 v3 (files dated 2025-09-22)"),
        ("OSM snapshot", osm_snapshot),
        ("snkit commit", snkit),
        ("Repository commit", git("rev-parse", "HEAD")
         + (" (with uncommitted changes)" if dirty else "")),
        ("config.json sha256", __import__("hashlib").sha256(
            Path(config_path).read_bytes()).hexdigest()),
        ("Cost tables", parameters["status"]),
    ]
    sheet = add_sheet(workbook, "Version", version, header=("Item", "Value"))
    workbook.move_sheet(sheet, offset=-(len(workbook.sheetnames) - 1))
    add_sheet(workbook, "Scope and methods", SCOPE_AND_METHODS)
    add_sheet(workbook, "Costs", COSTS)
    add_sheet(workbook, "Cost tables", COST_TABLES,
              header=("File", "Column Name", "Content"))
    add_sheet(workbook, "OurAirports", OURAIRPORTS, header=("Column Name", "Content"))
    add_sheet(workbook, "Known limitations", LIMITATIONS, header=("Limitation",))
    workbook.save(output)


if __name__ == "__main__":
    main()
