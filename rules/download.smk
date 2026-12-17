"""Fetch public incoming datasets.

The default package combines these public datasets with the authors' manual
preparation files staged under ``incoming/opsis_aftdb_preparation``. See
``tools/stage_preparation.py`` and ``tools/recover_preparation.py`` for the
read-only archive import and the provenance of recovered project geometries.
The workflow itself does not read from the archive.

Road topology is rebuilt from the configured OSM snapshot by processing rules;
no historical Open-Gira network is used as a replacement. Rail uses the pinned
trg-rail base and the staged project geometry. Airport topology and all five
supplementary road corridors also have processing rules. River topology,
port attachment and final waterway routing have separate cached stages.

The three PortWatch 2019-2024 average tables are currently staged from the
legacy preparation files. Replacing them with an aggregation of the public
daily activity table remains future work and requires matching its definitions.

Optional validation and plotting targets still need additional authored inputs,
including Google Places station matches, administrative lookup tables, the
port validation set, and rail validation spreadsheets. They are not required
by the ten-file package target.
"""

# Natural Earth
# - {INCOMING}/natural_earth/
#   - ne_10m_admin_0_countries
#   - ne_10m_lakes
#   - ne_110m_admin_0_countries
NATURAL_EARTH_VERSION = "5.1.2"
NATURAL_EARTH_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v{version}/{folder}/{layer}"
NATURAL_EARTH_EXTENSIONS = [".shp", ".shx", ".dbf", ".prj", ".cpg"]

# Each output path ends in the extension to fetch, so one loop covers them all.
NATURAL_EARTH_SHELL = """
for path in {output}; do
    mkdir -p "$(dirname "$path")"
    curl -fsSL "{params.url}.${{path##*.}}" -o "$path"
done
"""

rule download_natural_earth_countries:
    """Country outlines used as the basemap for every map"""
    output:
        multiext(
            f"{INCOMING}/natural_earth/ne_10m_admin_0_countries",
            *NATURAL_EARTH_EXTENSIONS,
        ),
    params:
        url=NATURAL_EARTH_URL.format(
            version=NATURAL_EARTH_VERSION,
            folder="10m_cultural",
            layer="ne_10m_admin_0_countries",
        ),
    shell:
        NATURAL_EARTH_SHELL


rule download_natural_earth_lakes:
    """Lakes, drawn over the basemap so that they read as water not land"""
    output:
        multiext(
            f"{INCOMING}/natural_earth/ne_10m_lakes",
            *NATURAL_EARTH_EXTENSIONS,
        ),
    params:
        url=NATURAL_EARTH_URL.format(
            version=NATURAL_EARTH_VERSION,
            folder="10m_physical",
            layer="ne_10m_lakes",
        ),
    shell:
        NATURAL_EARTH_SHELL


rule download_natural_earth_countries_110m:
    """Coarser country outlines, used to look up ISO3 codes for port points"""
    output:
        multiext(
            f"{INCOMING}/natural_earth/ne_110m_admin_0_countries",
            *NATURAL_EARTH_EXTENSIONS,
        ),
    params:
        url=NATURAL_EARTH_URL.format(
            version=NATURAL_EARTH_VERSION,
            folder="110m_cultural",
            layer="ne_110m_admin_0_countries",
        ),
    shell:
        NATURAL_EARTH_SHELL

rule download_natural_earth:
    """Download all
    """
    input:
        rules.download_natural_earth_countries.output,
        rules.download_natural_earth_lakes.output,
        rules.download_natural_earth_countries_110m.output,


# OpenStreetMap planet
# - {INCOMING}/osm/
#   - planet-{snapshot}.osm.pbf
#   - africa-{snapshot}.osm.pbf
# - Extract Africa from full planet
# - Every weekly planet snapshot since 2013 is kept; Geofabrik keeps 90 days.
OSM_PLANET_BUCKET = "osm-planet-eu-central-1"


rule download_osm_planet:
    """Fetch one weekly OSM planet snapshot, and check it against its md5.

    Roughly 90GB. Snakemake will not re-fetch it once it is on disk, but the
    first run of this rule is a long one, and ``osm_extract_africa`` is the only
    thing that reads it.
    """
    output:
        planet=protected(f"{INCOMING}/osm/planet-{OSM_SNAPSHOT}.osm.pbf"),
    params:
        # snapshots are in the bucket folder /planet/pbf/{yyyy}
        # with filename planet-{yymmdd}.osm.pbf
        # we save to planet-{yyyymmdd}.osm.pbf i.e. {config['osm_snapshot']} wildcard should be yyyymmdd
        url=f"s3://{OSM_PLANET_BUCKET}/planet/pbf/{config['osm_snapshot'][:4]}/planet-{config['osm_snapshot'][2:]}.osm.pbf",
    shell:
        """
        mkdir -p $(dirname "{output.planet}")
        aws s3 --no-sign-request cp {params.url} "{output.planet}"
        aws s3 --no-sign-request cp "{params.url}.md5" "{output.planet}.md5"
        expected=$(cut -d ' ' -f 1 "{output.planet}.md5")
        printf '%s  %s\n' "$expected" "{output.planet}" | md5sum -c -
        """


rule africa_clip_polygon:
    """Dissolve the Natural Earth countries into one Africa clip polygon."""
    input:
        script=f"{PREPROCESS}/africa_extent.py",
        countries=BASEMAP_COUNTRIES,
        scope=AFRICA_SCOPE,
    output:
        polygon=f"{INCOMING}/osm/africa.geojson",
    shell:
        """
        python "{input.script}" \
            --countries "{input.countries}" \
            --scope "{input.scope}" \
            --output-polygon "{output.polygon}"
        """


rule osm_extract_africa:
    """Cut the Africa extract out of the planet file.
    """
    input:
        planet=f"{INCOMING}/osm/planet-{config['osm_snapshot']}.osm.pbf",
        polygon=f"{INCOMING}/osm/africa.geojson",
    output:
        pbf=f"{INCOMING}/osm/africa-{config['osm_snapshot']}.osm.pbf",
    shell:
        """
        osmium extract \
            --polygon "{input.polygon}" \
            --strategy complete_ways \
            --overwrite \
            --output "{output.pbf}" \
            "{input.planet}"
        """


# trg-rail network
# Consider future work to reproduce edits and incorporate OSM updates
AFRICA_RAIL_REPO = "https://raw.githubusercontent.com/trg-rail/africa_rail_network"
AFRICA_RAIL_COMMIT = "0a58a7d18ebae554af1fc1054fcaf5e175a895cb"


rule download_africa_rail_network:
    """Fetch the trg-rail network and node layers.

    ``rail_data_cleaning`` reads the nodes as raw GeoJSON and the edges as the
    ``edges`` layer of a GeoPackage, so the edges are converted below.
    """
    output:
        edges=f"{INCOMING}/africa_rail_network/network_data/africa_rail_network.geojson",
        nodes=f"{INCOMING}/africa_rail_network/network_data/africa_rail_nodes.geojson",
    params:
        base=f"{AFRICA_RAIL_REPO}/{AFRICA_RAIL_COMMIT}/network",
    shell:
        """
        mkdir -p "$(dirname "{output.edges}")"
        curl -fsSL "{params.base}/africa_rail_network.geojson" -o "{output.edges}"
        curl -fsSL "{params.base}/africa_rail_nodes.geojson" -o "{output.nodes}"
        """


rule convert_africa_railways:
    """Write the rail edges out as GeoPackage."""
    input:
        edges=f"{INCOMING}/africa_rail_network/network_data/africa_rail_network.geojson",
    output:
        railways=f"{INCOMING}/africa_rail_network/network_data/africa_railways.gpkg",
    shell:
        """
        gdal vector convert "{input.edges}" "{output.railways}" --output-layer edges
        """


rule extract_usgs_africa_gis:
    """Compilation of Geospatial Data (GIS) for the Mineral Industries and
    Related Infrastructure of Africa, USGS https://doi.org/10.5066/P97EQWXP
    - {INCOMING}/usgs_2021_africa/a. Africa_GIS Shapefiles/
    - AFR_Political_ADM0_Boundaries.shp
    - AFR_Infra_Transport_Ports.shp
    - AFR_Mineral_Facilities.shp

    Manually download 'Africa_GIS Supporting Data.zip'

    from https://www.sciencebase.gov/catalog/item/607611a9d34e018b3201cbbf

    to {INCOMING}/usgs_2021_africa

    """
    input:
        zip=f"{INCOMING}/usgs_2021_africa/Africa_GIS Supporting Data.zip"
    output:
        boundaries=AFRICA_ADM0_USGS,
        ports=USGS_PORTS,
        facilities=(
            f"{INCOMING}/usgs_2021_africa/a. Africa_GIS Shapefiles/"
            "AFR_Mineral_Facilities.shp"
        ),
    params:
        folder=f"{INCOMING}/usgs_2021_africa",
    shell:
        """
        mkdir -p "{params.folder}"
        unzip -o -q "{params.folder}/Africa_GIS Supporting Data.zip" -d "{params.folder}"
        cd "{params.folder}/a. Africa_GIS Shapefiles"
        pwd
        find . -name "*.zip" -exec unzip -n {{}} \\;
        """


rule download_african_development_corridors:
    """African Development Corridors Database 2022, from Dryad.

    Manually download 'AfricanDevelopmentCorridorDatabase2022.gpkg.gpkg'

    from https://datadryad.org/dataset/doi:10.5061/dryad.9kd51c5hw

    to {INCOMING}/africa_corridor_developments/AfricanDevelopmentCorridorDatabase2022.gpkg
    """
    output:
        corridors=CORRIDOR_DB,
    params:
        url="https://datadryad.org/api/v2/datasets/doi%3A10.5061%2Fdryad.9kd51c5hw/download",
        folder=f"{INCOMING}/africa_corridor_developments",
    shell:
        """
        echo "Download manually from https://datadryad.org/dataset/doi:10.5061/dryad.9kd51c5hw to {output.corridors}"
        """


rule download_global_port_supply_chains:
    """Verschuur et al. 2022 port network and statistics, from Mendeley Data.
    https://doi.org/10.17632/vzzy3b9gg4.1

    Mendeley's dataset metadata includes a download URL for each published file,
    so the rule pulls the three available files by name.

    The folder layout under ``Network`` and ``Port_statistics`` is the dataset's
    own.

    TODO: the utilization table is not published there and mustbe provided
    separately.
    """
    output:
        nodes=f"{INCOMING}/verschuur_2022_global_ports/Network/nodes_maritime.gpkg",
        value=f"{INCOMING}/verschuur_2022_global_ports/Port_statistics/port_locations_value.csv",
        weight=f"{INCOMING}/verschuur_2022_global_ports/Port_statistics/port_locations_weight.csv",
        # utilization=f"{INCOMING}/verschuur_2022_global_ports/Port_statistics/port_utilizations.csv",
    params:
        api="https://data.mendeley.com/public-api/datasets/vzzy3b9gg4",
        folder=f"{INCOMING}/verschuur_2022_global_ports",
    shell:
        """
        mkdir -p "{params.folder}"
        curl -fsSL "{params.api}" -o "{params.folder}/files.json"
        for path in {output}; do
            name="$(basename "$path")"
            url="$(jq -r --arg name "$name" \
                '.files[] | select(.filename == $name) | .content_details.download_url' \
                "{params.folder}/files.json")"
            test -n "$url" || {{ echo "No Mendeley file named $name"; exit 1; }}
            mkdir -p "$(dirname "$path")"
            curl -fsSL "$url" -o "$path"
        done
        rm "{params.folder}/files.json"
        """


# PortWatch is available through ArcGIS Hub site.
PORTWATCH_DOWNLOAD = "https://hub.arcgis.com/api/v3/datasets"
PORTWATCH_PORTS_ITEM = "acc668d199d1472abaaf2467133d4ca4_0"


rule download_portwatch_ports:
    """IMF PortWatch port locations. https://portwatch.imf.org/

    The three "average_2019-2024" port statistics tables are staged in the
    preparation bundle (aggregates of PortWatch's daily port activity).
    """
    output:
        ports=f"{INCOMING}/portwatch/Ports.shp",
    params:
        ports_url=f"{PORTWATCH_DOWNLOAD}/{PORTWATCH_PORTS_ITEM}/downloads/data?format=shp&spatialRefId=4326&where=1%3D1",
        folder=f"{INCOMING}/portwatch",
    shell:
        """
        mkdir -p "{params.folder}"
        curl -fsSL "{params.ports_url}" -o "{params.folder}/ports.zip"
        unzip -o -q -j "{params.folder}/ports.zip" -d "{params.folder}"
        rm "{params.folder}/ports.zip"
        """


rule download_ourairports:
    """OurAirports airport table

    Since 2021, hosted at GitHub - see https://ourairports.com/data/
    """
    output:
        airports=f"{INCOMING}/airports/airports.csv",
    params:
        url="https://davidmegginson.github.io/ourairports-data/airports.csv",
    shell:
        """
        mkdir -p "$(dirname "{output.airports}")"
        curl -fsSL "{params.url}" -o "{output.airports}"
        """


rule ourairports_africa_layer:
    """OurAirports conversion to Geopackage"""
    input:
        airports=f"{INCOMING}/airports/airports.csv",
    output:
        airports=f"{INCOMING}/airports/africa_airports_ourairport.gpkg",
    shell:
        """
        gdal vector pipeline \
            ! read "{input.airports}" \
            ! make-point --x longitude_deg --y latitude_deg --output-crs EPSG:4326 \
            ! filter --where "continent = 'AF'" \
            ! write "{output.airports}" --overwrite
        """


rule download_world_bank_global_airports:
    """World Bank Global Airports point layer

    https://datacatalog.worldbank.org/search/dataset/0038117/Global-Airports

    Read by airport_network.
    """
    output:
        csv=f"{INCOMING}/world_bank_2023_airports/airport_volume_airport_locations.csv",
        shp=f"{INCOMING}/world_bank_2023_airports/airport_flows.shp",
    shell:
        """
        dir="$(dirname "{output.csv}")"
        mkdir -p "$dir"
        curl -fsSL -o "{output.csv}" \
            https://datacatalogfiles.worldbank.org/ddh-published/0038117/2/DR0046411/airport_volume_airport_locations.csv
        curl -fsSL -o "$dir/airport_flows.zip" \
            https://datacatalogfiles.worldbank.org/ddh-published/0038117/2/DR0046413/airport_flows.zip
        unzip -o "$dir/airport_flows.zip" -d "$dir"
        """


# The 54 African states
AFRICA_ISO3 = [
    "AGO", "BDI", "BEN", "BFA", "BWA", "CAF", "CIV", "CMR", "COD", "COG",
    "COM", "CPV", "DJI", "DZA", "EGY", "ERI", "ETH", "GAB", "GHA", "GIN",
    "GMB", "GNB", "GNQ", "KEN", "LBR", "LBY", "LSO", "MAR", "MDG", "MLI",
    "MOZ", "MRT", "MUS", "MWI", "NAM", "NER", "NGA", "RWA", "SDN", "SEN",
    "SLE", "SOM", "SSD", "STP", "SWZ", "SYC", "TCD", "TGO", "TUN", "TZA",
    "UGA", "ZAF", "ZMB", "ZWE",
]


# HeiGIT road surface from Mapillary street-level imagery (Randhawa et al. 2025)
# - {INCOMING}/randhawa_2025_road_surface/heigit_{iso3}_roadsurface_lines.gpkg, manifest.json
MAPILLARY_SURFACE_MANIFEST = f"{INCOMING}/randhawa_2025_road_surface/manifest.json"


rule download_mapillary_road_surface:
    """HeiGIT road surface (Mapillary), one GeoPackage per country from HDX.

    https://doi.org/10.1016/j.isprsjprs.2025.02.020
    """
    input:
        script="scripts/download/heigit_road_surface.py",
    output:
        manifest=MAPILLARY_SURFACE_MANIFEST,
    params:
        iso3=",".join(AFRICA_ISO3),
        folder=f"{INCOMING}/randhawa_2025_road_surface",
    shell:
        """
        python {input.script:q} --title "Road Surface Data" --iso3 {params.iso3} \
            --file-name "heigit_{{iso3}}_roadsurface_lines.gpkg" \
            --output-dir {params.folder:q} --manifest {output.manifest:q}
        """


# HeiGIT Planet Road Surface (PlanetScope-derived surface, width, passability)
# - {INCOMING}/heigit_planet_road_surface/{ISO3}.gpkg, manifest.json
# In scope: the 54 African states, the African territories, and Spain and
# Portugal for the Canaries and Madeira (joined on OSM way ID, so only ways in
# the Africa extract are used).
PLANET_SURFACE_ISO3 = AFRICA_ISO3 + ["ESH", "MYT", "REU", "SHN", "ESP", "PRT"]
PLANET_SURFACE_MANIFEST = f"{INCOMING}/heigit_planet_road_surface/manifest.json"


rule download_planet_road_surface:
    """HeiGIT Planet Road Surface, one GeoPackage per country from HDX.

    https://data.humdata.org/organization/heidelberg-institute-for-geoinformation-technology
    Licence: non-commercial use only (PlanetScope derivative).
    """
    input:
        script="scripts/download/heigit_road_surface.py",
    output:
        manifest=PLANET_SURFACE_MANIFEST,
    params:
        iso3=",".join(PLANET_SURFACE_ISO3),
        folder=f"{INCOMING}/heigit_planet_road_surface",
    shell:
        """
        python {input.script:q} --title "Planet Road Surface, Width, and Passability Data" \
            --iso3 {params.iso3} --output-dir {params.folder:q} --manifest {output.manifest:q}
        """


# Copernicus DEM GLO-30 (1 arcsecond), every tile in a box around Africa and
# its islands (Cabo Verde to Rodrigues, Tristan da Cunha to Tunisia).
# - {INCOMING}/copernicus_glo30/Copernicus_DSM_COG_10_*_DEM.tif, manifest.json
GLO30_MANIFEST = f"{INCOMING}/copernicus_glo30/manifest.json"
GLO30_BBOX = "-26,-41,64,38"  # west,south,east,north (tile corners)


rule download_copernicus_glo30:
    """Copernicus GLO-30 DEM tiles in GLO30_BBOX (AWS Open Data).

    https://registry.opendata.aws/copernicus-dem/
    """
    input:
        script="scripts/download/copernicus_glo30.py",
    output:
        manifest=GLO30_MANIFEST,
    params:
        folder=f"{INCOMING}/copernicus_glo30",
        bbox=GLO30_BBOX,
    threads: 8
    shell:
        """
        python {input.script:q} --bbox={params.bbox} --output-dir {params.folder:q} \
            --manifest {output.manifest:q} --workers {threads}
        """
