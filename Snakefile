"""Snakemake workflow for the African Transport Systems Database (AfTS-Db).

The workflow is split into stages, one rule file per stage:

    rules/download.smk  fetch the incoming data that can be fetched
    rules/process.smk   build the database from the incoming data
    rules/validate.smk  compare the database against reference datasets
    rules/plot.smk      map and chart the finished database

"""
import os
from datetime import datetime
from pathlib import Path

from snakemake.exceptions import WorkflowError

# Native snkit uses Rayon rather than SNKIT_PROCESSES. Default to one native
# thread per job; rules with an explicit thread budget override this value.
os.environ.setdefault("RAYON_NUM_THREADS", "1")

if not config:
    configfile: "config.json"


# normpath drops any "./" prefix, which snakemake warns about on every path
PATHS = {key: os.path.normpath(value) for key, value in config["paths"].items()}
INCOMING = PATHS["incoming_data"]
PREPARATION = f"{INCOMING}/opsis_aftdb_preparation"
DATA = PATHS["data"]
FIGURES = PATHS["figures"]
RESULTS = PATHS["results"]

PREPROCESS = "scripts/preprocess"
PLOT = "scripts/plot"
MAPS_AND_STATS = "scripts/stats"

# Data layers read inside aftdb.plot.maps.plot_africa_basemap(),
# plot_africa_basemap2(), plot_global_basemap() and plot_ccg_basemap().
BASEMAP_COUNTRIES = f"{INCOMING}/natural_earth/ne_10m_admin_0_countries.shp"
BASEMAP_LAKES = f"{INCOMING}/natural_earth/ne_10m_lakes.shp"
COUNTRY_CODES = f"{PREPARATION}/admin_boundaries/ccg_country_codes.csv"

# Frequently reused source datasets.
AFRICA_ADM0_USGS = (
    f"{INCOMING}/usgs_2021_africa/a. Africa_GIS Shapefiles/"
    "AFR_Political_ADM0_Boundaries.shp"
)
# Geographic scope (tracked): Africa plus listed islands and territories.
AFRICA_SCOPE = "africa_scope.json"
# Country boundaries for ISO3 attribution in every mode: USGS Africa ADM0 first
# (Western Sahara whole), then scope parts and Natural Earth for the rest.
AFRICA_ADM0 = f"{DATA}/boundaries/africa_adm0.gpkg"
USGS_PORTS = (
    f"{INCOMING}/usgs_2021_africa/a. Africa_GIS Shapefiles/"
    "AFR_Infra_Transport_Ports.shp"
)
CORRIDOR_DB = (
    f"{INCOMING}/africa_corridor_developments/"
    "AfricanDevelopmentCorridorDatabase2022.gpkg"
)
NE_110M_COUNTRIES = f"{INCOMING}/natural_earth/ne_110m_admin_0_countries.shp"

# The OpenStreetMap snapshot to build from, as yyyymmdd. Planet files are cut on
# Mondays, so this has to be a Monday - rules/download.smk cuts the Africa
# extract out of the planet file for this date.
OSM_SNAPSHOT = str(config.get("osm_snapshot", "20260928"))
if len(OSM_SNAPSHOT) == 6:
    OSM_SNAPSHOT = "20" + OSM_SNAPSHOT
if datetime.strptime(OSM_SNAPSHOT, "%Y%m%d").weekday() != 0:
    raise ValueError("osm_snapshot must name a Monday planet snapshot")
config["osm_snapshot"] = OSM_SNAPSHOT
OSM_AFRICA_PBF = f"{INCOMING}/osm/africa-{OSM_SNAPSHOT}.osm.pbf"


# Workflow intermediates are one GeoParquet file per layer, named by stage
# from a "{layer}" template (see aftdb.io); package files stay GeoPackages.
def layer_files(template, prefix="", layers=("nodes", "edges")):
    """The files of a "{layer}" template, keyed ``prefix + layer``."""
    return {f"{prefix}{layer}": template.format(layer=layer) for layer in layers}


def layer_template(template):
    """A "{layer}" template as a rule param; a function, so snakemake does not
    expand "{layer}" as a wildcard."""
    return lambda wildcards: template


AIRPORT_ROUTES = f"{DATA}/airports/airport_{{layer}}_routes.geoparquet"
AIRPORT_CLEANED = f"{DATA}/airports/airport_{{layer}}_cleaned.geoparquet"
AIRPORT_IATA = f"{DATA}/airports/airport_{{layer}}_iata.geoparquet"
AIRPORT_ANCHORED = f"{DATA}/airports/airport_{{layer}}_anchored.geoparquet"
MARITIME_GLOBAL_MATCHED = f"{DATA}/maritime/maritime_global_{{layer}}_matched.geoparquet"
MARITIME_AFRICA_MATCHED = f"{DATA}/maritime/maritime_africa_{{layer}}_matched.geoparquet"
MARITIME_GLOBAL_PORTWATCH = f"{DATA}/maritime/maritime_global_{{layer}}_portwatch.geoparquet"
MARITIME_AFRICA_PORTWATCH = f"{DATA}/maritime/maritime_africa_{{layer}}_portwatch.geoparquet"
MULTIMODAL_LINKS = f"{DATA}/multimodal/multimodal_{{layer}}_links.geoparquet"


# Contents of Zenodo record 17861120 (v3). Networks are rebuilt; the schema
# documentation is a static input retained from the reference release.
PACKAGE_INPUTS = {
    **{
        f"africa_{mode}_network.gpkg":
        f"{DATA}/infrastructure/africa_{mode}_network_withsources.gpkg"
        for mode in ("roads", "railways", "maritime", "iww", "airport")
    },
    "africa_multimodal.gpkg": f"{DATA}/infrastructure/africa_multimodal_withsources.gpkg",
    "africa_airport_ourairport.gpkg": f"{DATA}/infrastructure/africa_airport_ourairport.gpkg",
    "africa_corridors_costs.csv": f"{DATA}/infrastructure/africa_corridors_costs.csv",
    "africa_rails_costs.csv": f"{DATA}/infrastructure/africa_rails_costs.csv",
    "METADATA.xlsx": config.get("package_metadata", f"{DATA}/metadata/METADATA.xlsx"),
}


# The core and minor road layers, as GeoParquet datasets partitioned on layer.
PACKAGE_DATASETS = {
    "africa_roads_edges": f"{DATA}/roads/africa_roads_edges",
    "africa_roads_nodes": f"{DATA}/roads/africa_roads_nodes",
}


rule all:
    """Build the package: the ten files of Zenodo v3 plus the road datasets."""
    input:
        expand(f"{DATA}/zenodo/next/{{filename}}", filename=PACKAGE_INPUTS),
        expand(f"{DATA}/zenodo/next/{{dataset}}", dataset=PACKAGE_DATASETS),


rule review_maps:
    """Review maps: facility access close-ups and corridor before/after routes."""
    input:
        f"{FIGURES}/facility_access",
        f"{FIGURES}/corridor_review",


include: "rules/download.smk"
include: "rules/process.smk"
include: "rules/validate.smk"
include: "rules/plot.smk"
include: "rules/package.smk"
