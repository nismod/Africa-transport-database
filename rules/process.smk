"""Build the transport database from the incoming data.

One rule per script under ``scripts/preprocess``, in roughly the order they are
meant to run: OpenStreetMap extracts, then each mode (maritime, rail, road, air,
inland waterways), then the multi-modal links that join them, then the
finishing passes that add derived columns and data-source citations.

The preprocessing scripts that match against reference datasets rather than
build a layer live in ``validate.smk`` instead.
"""


# ---------------------------------------------------------------------------
# OpenStreetMap extracts
# ---------------------------------------------------------------------------


rule osm_transport_areas:
    """Extract airport (aeroway), port and rail station areas from the Africa OSM PBF extract."""
    input:
        script=f"{PREPROCESS}/osm_transport_areas.py",
        pbf=OSM_AFRICA_PBF,
    output:
        pbf=temp(f"{INCOMING}/osm/africa-transport-areas-{OSM_SNAPSHOT}.osm.pbf"),
        areas=f"{DATA}/osm/africa_transport_areas.geoparquet",
    params:
        expression=" ".join([
            "nwr/aeroway=aerodrome,terminal,apron,hangar,runway,stopway,taxiway",
            "wr/landuse=port,harbour",
            "wr/industrial=port,harbour",
            "wr/harbour=yes",
            "wr/railway=station",
            "wr/building=train_station",
        ]),
    shell:
        """
        osmium tags-filter {input.pbf:q} {params.expression} --overwrite --output {output.pbf:q}
        python {input.script:q} --pbf {output.pbf:q} --output {output.areas:q}
        """


rule osm_waterways:
    """Extract river and canal ways from the Africa OSM PBF extract."""
    input:
        script=f"{PREPROCESS}/osm_waterways.py",
        pbf=OSM_AFRICA_PBF,
    output:
        pbf=temp(f"{INCOMING}/osm/africa-waterways-{OSM_SNAPSHOT}.osm.pbf"),
        ways=f"{DATA}/osm/africa_waterways.geoparquet",
    shell:
        """
        osmium tags-filter {input.pbf:q} w/waterway=river,canal --overwrite --output {output.pbf:q}
        python {input.script:q} --pbf {output.pbf:q} --output {output.ways:q}
        """


rule extract_suez:
    """Turn the Suez Canal OSM waterways into a topological network.

    Potential future case to expand this and handle similar crossings like
    the Panama Canal, to refine verschuur_2022_global_ports network.
    """
    input:
        utils="src/aftdb/utils.py",
        script=f"{PREPROCESS}/extract_suez.py",
        waterways=f"{DATA}/osm/africa_waterways.geoparquet",
        global_ports=f"{INCOMING}/verschuur_2022_global_ports/Network/nodes_maritime.gpkg",
    output:
        # Layers "nodes" and "edges" are written into the same GeoPackage.
        network=f"{DATA}/maritime/suez_canal_network.gpkg",
    shell:
        """
        python "{input.script}" \
            --waterways "{input.waterways}" \
            --global-ports "{input.global_ports}" \
            --output-network "{output.network}"
        """


# ---------------------------------------------------------------------------
# maritime ports
# ---------------------------------------------------------------------------


rule ports_data_cleaning:
    """Match USGS, corridor and global port datasets into the maritime network.
    """
    input:
        utils="src/aftdb/utils.py",
        script=f"{PREPROCESS}/ports_data_cleaning.py",
        scope=AFRICA_SCOPE,
        global_ports=f"{INCOMING}/verschuur_2022_global_ports/Network/nodes_maritime.gpkg",
        usgs_ports=USGS_PORTS,
        corridor_db=CORRIDOR_DB,
        africa_adm0=AFRICA_ADM0,
        maritime_edges=f"{PREPARATION}/ports/edges_maritime_corrected.gpkg",
        suez_network=f"{DATA}/maritime/suez_canal_network.gpkg",
        authored_edits="manual_edits/authored_edits.json",
    output:
        **layer_files(MARITIME_GLOBAL_MATCHED, "global_"),
        **layer_files(MARITIME_AFRICA_MATCHED, "africa_"),
    params:
        global_network=layer_template(MARITIME_GLOBAL_MATCHED),
        africa_network=layer_template(MARITIME_AFRICA_MATCHED),
    shell:
        """
        python "{input.script}" \
            --global-ports "{input.global_ports}" \
            --usgs-ports "{input.usgs_ports}" \
            --corridor-db "{input.corridor_db}" \
            --africa-adm0 "{input.africa_adm0}" \
            --maritime-edges "{input.maritime_edges}" \
            --suez-network "{input.suez_network}" \
            --authored-edits "{input.authored_edits}" \
            --scope "{input.scope}" \
            --output-global-network "{params.global_network}" \
            --output-africa-network "{params.africa_network}"
        """


rule ports_new_merge:
    """Merge the 2025 IMF PortWatch port statistics into the maritime network."""
    input:
        utils="src/aftdb/utils.py",
        script=f"{PREPROCESS}/ports_new_merge.py",
        scope=AFRICA_SCOPE,
        **layer_files(MARITIME_GLOBAL_MATCHED, "matched_"),
        ports_2025=f"{INCOMING}/portwatch/Ports.shp",
        port_calls=f"{PREPARATION}/portwatch/port_calls_average_2019-2024.csv",
        port_capacity=f"{PREPARATION}/portwatch/port_capacity_called_average_2019-2024.csv",
        port_turnaround=f"{PREPARATION}/portwatch/port_turn_around_time_average_2019-2024.csv",
    output:
        **layer_files(MARITIME_GLOBAL_PORTWATCH, "global_"),
        **layer_files(MARITIME_AFRICA_PORTWATCH, "africa_"),
    params:
        matched=layer_template(MARITIME_GLOBAL_MATCHED),
        global_network=layer_template(MARITIME_GLOBAL_PORTWATCH),
        africa_network=layer_template(MARITIME_AFRICA_PORTWATCH),
    shell:
        """
        python "{input.script}" \
            --global-network "{params.matched}" \
            --ports-2025 "{input.ports_2025}" \
            --port-calls "{input.port_calls}" \
            --port-capacity "{input.port_capacity}" \
            --port-turnaround "{input.port_turnaround}" \
            --scope "{input.scope}" \
            --output-global-network "{params.global_network}" \
            --output-africa-network "{params.africa_network}"
        """


# ---------------------------------------------------------------------------
# railways
# ---------------------------------------------------------------------------


rule rail_data_cleaning:
    """Build project intermediates in working data, then merge the rail network."""
    input:
        utils="src/aftdb/utils.py",
        rail="src/aftdb/rail.py",
        script=f"{PREPROCESS}/rail_data_cleaning.py",
        authored_edits="manual_edits/authored_edits.json",
        africa_adm0=AFRICA_ADM0,
        guinea_rail=f"{PREPARATION}/rail_projects/guinea_rail.shp",
        simandou=f"{PREPARATION}/rail_projects/17D.1.gpkg",
        togo=f"{PREPARATION}/rail_projects/togo_lines.gpkg",
        team=f"{PREPARATION}/rail_projects/Team.gpkg",
        # Isaka and East Africa are recovered from the v3 legacy network by
        # tools/recover_preparation.py; the staged Dar_es.gpkg and
        # eastafrica_rail.gpkg are different editions and are not used.
        isaka=f"{PREPARATION}/rail_projects/isaka_kigali_gitega_lines.gpkg",
        eastafrica=f"{PREPARATION}/rail_projects/eastafrica_lines.gpkg",
        kinshasa=f"{PREPARATION}/rail_projects/kinsasha_rail.gpkg",
        tanzania_sgr=f"{PREPARATION}/rail_projects/tanzania_sgr_lines.gpkg",
        africa_railways=f"{INCOMING}/africa_rail_network/network_data/africa_railways.gpkg",
        africa_rail_nodes=f"{INCOMING}/africa_rail_network/network_data/africa_rail_nodes.geojson",
    output:
        conakry=f"{DATA}/rail_projects/conakry-kankan_railway.gpkg",
        simandou=f"{DATA}/rail_projects/simandou_railway_project.gpkg",
        togo=f"{DATA}/rail_projects/togo_rail.gpkg",
        ghana_burkina=f"{DATA}/rail_projects/ghana_burkina_faso.gpkg",
        isaka=f"{DATA}/rail_projects/isaka_kigali_gitega_railway.gpkg",
        eastafrica=f"{DATA}/rail_projects/east_africa_railway.gpkg",
        kinshasa=f"{DATA}/rail_projects/kinshasa_ilebo_railway.gpkg",
        tanzania_sgr=f"{DATA}/rail_projects/tanzania_standard_gauge_railway.gpkg",
        standard_gauge=f"{DATA}/rail_projects/standard_gauge_railway.gpkg",
        network=f"{DATA}/infrastructure/africa_railways_network_uncurated.gpkg",
        gaps=f"{RESULTS}/rail-connectivity-gaps.csv",
        watch=f"{RESULTS}/rail-connectivity-gaps-watch.csv",
        joins=f"{RESULTS}/rail-connectivity-joins.csv",
    params:
        corridor_dir=f"{PREPARATION}/rail_projects",
        project_output_dir=f"{DATA}/rail_projects",
    shell:
        """
        python "{input.script}" \
            --africa-adm0 "{input.africa_adm0}" \
            --africa-railways "{input.africa_railways}" \
            --africa-rail-nodes "{input.africa_rail_nodes}" \
            --corridor-dir "{params.corridor_dir}" \
            --project-output-dir "{params.project_output_dir}" \
            --authored-edits "{input.authored_edits}" \
            --gap-report "{output.gaps}" \
            --join-report "{output.joins}" \
            --output-network "{output.network}"
        """


rule apply_curated_network_edits:
    """Replay small, guarded authored edits from the staged v3 recipe."""
    input:
        script=f"{PREPROCESS}/apply_manual_edits.py",
        edits=f"{PREPARATION}/manual_edits/legacy_edits.json",
        authored_edits="manual_edits/authored_edits.json",
        network=f"{DATA}/infrastructure/africa_{{mode}}_network_uncurated.gpkg",
    output:
        network=f"{DATA}/infrastructure/africa_{{mode}}_network.gpkg",
        report=f"{RESULTS}/{{mode}}-manual-edits.json",
    wildcard_constraints:
        mode="railways|iww",
    resources:
        mem_mb=4000,
    shell:
        """
        python {input.script:q} --network {input.network:q} --edits {input.edits:q} \
            --edits {input.authored_edits:q} \
            --mode {wildcards.mode:q} --output-network {output.network:q} --report {output.report:q}
        """


rule rails_costs:
    """Estimate replacement, investment and maintenance costs per railway line."""
    input:
        script=f"{PREPROCESS}/rails_costs.py",
        helper="src/aftdb/costs.py",
        parameters="cost_parameters.json",
        rail_network=f"{DATA}/infrastructure/africa_railways_network.gpkg",
        costs=f"{PREPARATION}/costs/Rail_Costs.xlsx",
    output:
        costs=f"{DATA}/infrastructure/africa_rails_costs.csv",
    shell:
        """
        python "{input.script}" \
            --rail-network "{input.rail_network}" \
            --parameters "{input.parameters}" \
            --costs "{input.costs}" \
            --output-costs "{output.costs}"
        """


# ---------------------------------------------------------------------------
# roads
# ---------------------------------------------------------------------------


# Match the thirteen normalized highway classes in the archived preparation.
# Link variants retain their parent classification during topology creation.
ROAD_HIGHWAY_CLASSES = [
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
    "residential", "track", "service", "construction", "living_street", "services", "escape",
]
ROAD_HIGHWAY_LINKS = [f"{name}_link" for name in (
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
)]


rule filter_osm_roads:
    """Retain the detailed road classes used in the archived preparation."""
    input:
        pbf=OSM_AFRICA_PBF,
    output:
        pbf=f"{INCOMING}/osm/africa-roads-{OSM_SNAPSHOT}.osm.pbf",
        info=f"{RESULTS}/osm-roads-info.json",
    params:
        expression="w/highway=" + ",".join(ROAD_HIGHWAY_CLASSES + ROAD_HIGHWAY_LINKS),
    shell:
        """
        osmium tags-filter {input.pbf:q} {params.expression:q} \
            --overwrite --output {output.pbf:q}
        osmium fileinfo --extended --json {output.pbf:q} > {output.info:q}
        """


rule africa_boundaries:
    """Country boundaries for ISO3 attribution, shared by every mode."""
    input:
        script=f"{PREPROCESS}/africa_boundaries.py",
        africa_adm0=AFRICA_ADM0_USGS,
        countries=BASEMAP_COUNTRIES,
        scope=AFRICA_SCOPE,
    output:
        boundaries=AFRICA_ADM0,
    shell:
        """
        python {input.script:q} --africa-adm0 {input.africa_adm0:q} \
            --countries {input.countries:q} --scope {input.scope:q} \
            --output {output.boundaries:q}
        """


# The C++ topology tool is built outside Snakemake: tools/road_topology/README.md.
ROAD_TOPOLOGY_BIN = config.get("road_topology_bin", "tools/road_topology/build/road_topology")


def road_topology_bin(wildcards):
    if not Path(ROAD_TOPOLOGY_BIN).is_file():
        raise WorkflowError(
            f"The road topology tool {ROAD_TOPOLOGY_BIN} is not built. Build it as "
            "described in tools/road_topology/README.md, or set road_topology_bin "
            "in config.json."
        )
    return ROAD_TOPOLOGY_BIN


rule road_topology:
    """Build the routable road topology: every road way cut at shared nodes.

    tools/road_topology writes edges and nodes; road_topology_countries.py adds
    ISO3 codes (aftdb.boundaries.assign_iso3) and sorts both by country, so
    later steps read one or a few countries with Parquet filters.
    """
    input:
        tool=road_topology_bin,
        script=f"{PREPROCESS}/road_topology_countries.py",
        pbf=f"{INCOMING}/osm/africa-roads-{OSM_SNAPSHOT}.osm.pbf",
        countries=AFRICA_ADM0,
        scope=AFRICA_SCOPE,
    output:
        raw_edges=temp(f"{DATA}/road_topology/raw_edges.parquet"),
        raw_nodes=temp(f"{DATA}/road_topology/raw_nodes.parquet"),
        edges=f"{DATA}/road_topology/edges.parquet",
        nodes=f"{DATA}/road_topology/nodes.parquet",
    resources:
        mem_mb=40000,
    shell:
        """
        {input.tool:q} {input.pbf:q} {output.raw_edges:q} {output.raw_nodes:q}
        python {input.script:q} --edges {output.raw_edges:q} --nodes {output.raw_nodes:q} \
            --countries {input.countries:q} --scope {input.scope:q} \
            --output-edges {output.edges:q} --output-nodes {output.nodes:q}
        """


ROAD_TOPOLOGY_EDGES = f"{DATA}/road_topology/edges.parquet"
ROAD_TOPOLOGY_NODES = f"{DATA}/road_topology/nodes.parquet"
ROADS_SELECTED = f"{DATA}/roads/road_{{layer}}_selected.geoparquet"
ROADS_ACCESS = f"{DATA}/roads/road_{{layer}}_access.geoparquet"
ROADS_CORRIDORS = f"{DATA}/roads/road_{{layer}}_corridors.geoparquet"
ROADS_CORE = f"{DATA}/roads/road_{{layer}}_core.geoparquet"
ROADS_POI_ACCESS = f"{DATA}/roads/poi_access.geoparquet"
ROAD_TERRAIN = f"{DATA}/roads/edge_terrain.parquet"
GLO30_SLOPE_MANIFEST = f"{DATA}/terrain/glo30_slope/manifest.json"


rule glo30_slope:
    """Slope tiles (degrees, Horn) derived once from the GLO-30 DEM tiles,
    with borders from neighbouring tiles."""
    input:
        script=f"{PREPROCESS}/glo30_slope.py",
        helper="src/aftdb/terrain.py",
        dem=GLO30_MANIFEST,
    output:
        manifest=GLO30_SLOPE_MANIFEST,
    params:
        folder=f"{DATA}/terrain/glo30_slope",
    threads: 16
    resources:
        mem_mb=32000,
    shell:
        """
        python -u {input.script:q} --dem-manifest {input.dem:q} --output-dir {params.folder:q} \
            --manifest {output.manifest:q} --workers {threads}
        """


rule road_terrain:
    """Terrain metrics for every topology edge from the Copernicus GLO-30 DEM:
    edges split at DEM cells (snail), slope and elevation aggregated by length."""
    input:
        script=f"{PREPROCESS}/road_terrain.py",
        helper="src/aftdb/terrain.py",
        edges=ROAD_TOPOLOGY_EDGES,
        dem=GLO30_MANIFEST,
        slope=GLO30_SLOPE_MANIFEST,
    output:
        terrain=ROAD_TERRAIN,
    threads: 12
    resources:
        mem_mb=48000,
    shell:
        """
        python -u {input.script:q} --edges {input.edges:q} --dem-manifest {input.dem:q} \
            --slope-manifest {input.slope:q} --workers {threads} --output {output.terrain:q}
        """
CORRIDOR_WORKBOOKS = [
    f"{PREPARATION}/corridors/{name}.xlsx"
    for name in ("road_corridors", "Lobito_corridor", "MDG_corridor", "NS_corridor",
                 "TA_corridor", "TSH_corridor")
]


rule road_selection:
    """Select the core road network: main roads, the island full networks and
    the paths connecting cities, ports, airports and stations to them."""
    input:
        script=f"{PREPROCESS}/road_selection.py",
        helper="src/aftdb/roadgraph.py",
        edges=ROAD_TOPOLOGY_EDGES,
        nodes=ROAD_TOPOLOGY_NODES,
        scope=AFRICA_SCOPE,
        population=f"{PREPARATION}/admin_boundaries/un_pop_df.gpkg",
        **layer_files(AIRPORT_IATA, "airports_"),
        **layer_files(MARITIME_AFRICA_PORTWATCH, "maritime_"),
        iww=f"{DATA}/infrastructure/africa_iww_network.gpkg",
        railways=f"{DATA}/infrastructure/africa_railways_network.gpkg",
    output:
        **layer_files(ROADS_SELECTED),
        poi_access=ROADS_POI_ACCESS,
    resources:
        mem_mb=40000,
    params:
        airports=layer_template(AIRPORT_IATA),
        maritime=layer_template(MARITIME_AFRICA_PORTWATCH),
    shell:
        """
        python {input.script:q} --edges {input.edges:q} --nodes {input.nodes:q} \
            --scope {input.scope:q} --population {input.population:q} \
            --airports "{params.airports}" --maritime "{params.maritime}" \
            --iww {input.iww:q} --railways {input.railways:q} \
            --output-edges {output.edges:q} --output-nodes {output.nodes:q} \
            --output-poi-access {output.poi_access:q}
        """


rule facility_access:
    """Anchor airports and ports on OSM areas; build their road access links.

    Access roads that are not yet in the selected network are added along the
    shortest full-topology path to it, tagged ``access_for``.
    """
    input:
        script=f"{PREPROCESS}/facility_access.py",
        helper="src/aftdb/access.py",
        **layer_files(AIRPORT_IATA, "airports_"),
        **layer_files(MARITIME_AFRICA_PORTWATCH, "maritime_"),
        iww=f"{DATA}/infrastructure/africa_iww_network.gpkg",
        areas=f"{DATA}/osm/africa_transport_areas.geoparquet",
        port_recipe="manual_edits/port_access_points.json",
        helper_graph="src/aftdb/roadgraph.py",
        **layer_files(ROADS_SELECTED, "road_"),
        topology_edges=ROAD_TOPOLOGY_EDGES,
        topology_nodes=ROAD_TOPOLOGY_NODES,
        boundaries=AFRICA_ADM0,
    output:
        **layer_files(AIRPORT_ANCHORED, "airports_"),
        **layer_files(ROADS_ACCESS, "road_"),
        links=f"{DATA}/infrastructure/africa_facility_access_links.gpkg",
        anchors=f"{RESULTS}/facility-anchors.csv",
        review=f"{RESULTS}/port-anchor-review.csv",
    resources:
        mem_mb=40000,
    params:
        airports=layer_template(AIRPORT_IATA),
        maritime=layer_template(MARITIME_AFRICA_PORTWATCH),
        output_airports=layer_template(AIRPORT_ANCHORED),
    shell:
        """
        python {input.script:q} --airports "{params.airports}" --maritime "{params.maritime}" \
            --iww {input.iww:q} --areas {input.areas:q} --port-recipe {input.port_recipe:q} \
            --road-edges {input.road_edges:q} --road-nodes {input.road_nodes:q} \
            --topology-edges {input.topology_edges:q} --topology-nodes {input.topology_nodes:q} \
            --boundaries {input.boundaries:q} \
            --output-airports "{params.output_airports}" \
            --output-road-edges {output.road_edges:q} --output-road-nodes {output.road_nodes:q} \
            --output-links {output.links:q} --output-anchors {output.anchors:q} \
            --output-port-review {output.review:q}
        """


rule road_corridors:
    """Route the named road corridors (all six workbooks) on the full topology
    and add the routes to the road network."""
    input:
        script=f"{PREPROCESS}/road_corridors.py",
        helper="src/aftdb/corridors.py",
        helper_graph="src/aftdb/roadgraph.py",
        **layer_files(ROADS_ACCESS, "road_"),
        topology_edges=ROAD_TOPOLOGY_EDGES,
        topology_nodes=ROAD_TOPOLOGY_NODES,
        workbooks=CORRIDOR_WORKBOOKS,
        boundaries=AFRICA_ADM0,
        authored_edits="manual_edits/authored_edits.json",
    output:
        **layer_files(ROADS_CORRIDORS, "road_"),
        legs=f"{RESULTS}/road-corridor-routing.csv",
        review=f"{RESULTS}/road-corridor-review.gpkg",
    resources:
        mem_mb=40000,
    params:
        workbooks=lambda wildcards, input: " ".join(f"--workbook {w!r}" for w in input.workbooks),
    shell:
        """
        python {input.script:q} --road-edges {input.road_edges:q} --road-nodes {input.road_nodes:q} \
            --topology-edges {input.topology_edges:q} --topology-nodes {input.topology_nodes:q} \
            {params.workbooks} --boundaries {input.boundaries:q} \
            --authored-edits {input.authored_edits:q} \
            --output-edges {output.road_edges:q} --output-nodes {output.road_nodes:q} \
            --output-legs {output.legs:q} --output-review {output.review:q}
        """


rule road_core:
    """Finish the core road network: published columns, components and costs."""
    input:
        script=f"{PREPROCESS}/road_core.py",
        helper="src/aftdb/costs.py",
        schema="src/aftdb/roads.py",
        **layer_files(ROADS_CORRIDORS, "road_"),
        costs=f"{PREPARATION}/costs/Roads_Costs.xlsx",
        parameters="cost_parameters.json",
        surface_helper="src/aftdb/surface.py",
        planet=PLANET_SURFACE_MANIFEST,
        terrain=ROAD_TERRAIN,
    output:
        **layer_files(ROADS_CORE, "road_"),
    params:
        osm_snapshot=OSM_SNAPSHOT,
    resources:
        mem_mb=24000,
    shell:
        """
        python {input.script:q} --edges {input.road_edges:q} --nodes {input.road_nodes:q} \
            --costs {input.costs:q} --parameters {input.parameters:q} \
            --planet-manifest {input.planet:q} --terrain {input.terrain:q} \
            --osm-snapshot {params.osm_snapshot} \
            --output-edges {output.road_edges:q} --output-nodes {output.road_nodes:q}
        """


rule road_layers:
    """Write the core and minor road layers (GeoParquet, partitioned on
    ``layer``) and the core network as the v3 GeoPackage; check that core and
    minor are disjoint and together the whole topology."""
    input:
        script=f"{PREPROCESS}/road_layers.py",
        schema="src/aftdb/roads.py",
        **layer_files(ROADS_CORE, "core_"),
        topology_edges=ROAD_TOPOLOGY_EDGES,
        topology_nodes=ROAD_TOPOLOGY_NODES,
        planet=PLANET_SURFACE_MANIFEST,
        terrain=ROAD_TERRAIN,
    output:
        edges=directory(f"{DATA}/roads/africa_roads_edges"),
        nodes=directory(f"{DATA}/roads/africa_roads_nodes"),
        network=f"{DATA}/infrastructure/africa_roads_network_withsources.gpkg",
        report=f"{RESULTS}/road-layers.json",
    params:
        osm_snapshot=OSM_SNAPSHOT,
    resources:
        mem_mb=32000,
    shell:
        """
        python {input.script:q} --core-edges {input.core_edges:q} --core-nodes {input.core_nodes:q} \
            --topology-edges {input.topology_edges:q} --topology-nodes {input.topology_nodes:q} \
            --planet-manifest {input.planet:q} --terrain {input.terrain:q} \
            --osm-snapshot {params.osm_snapshot} \
            --output-edges-dataset {output.edges:q} --output-nodes-dataset {output.nodes:q} \
            --output-network {output.network:q} --output-report {output.report:q}
        """


rule corridors_costs:
    """Estimate replacement, upgrade and maintenance costs per road corridor."""
    input:
        script=f"{PREPROCESS}/corridors_costs.py",
        helper="src/aftdb/costs.py",
        parameters="cost_parameters.json",
        road_edges=ROADS_CORE.format(layer="edges"),
        costs=f"{PREPARATION}/costs/Roads_Costs.xlsx",
    output:
        corridor_costs=f"{DATA}/infrastructure/africa_corridors_costs.csv",
    shell:
        """
        python {input.script:q} --road-edges {input.road_edges:q} \
            --parameters {input.parameters:q} --costs {input.costs:q} \
            --output-corridor-costs {output.corridor_costs:q}
        """


# ---------------------------------------------------------------------------
# airports
# ---------------------------------------------------------------------------


rule airport_network:
    """Create the initial route network from World Bank points and flows."""
    input:
        script=f"{PREPROCESS}/airport_network.py",
        scope=AFRICA_SCOPE,
        boundaries=AFRICA_ADM0,
        locations=f"{INCOMING}/world_bank_2023_airports/airport_volume_airport_locations.csv",
        flows=f"{INCOMING}/world_bank_2023_airports/airport_flows.shp",
        ourairports=f"{INCOMING}/airports/africa_airports_ourairport.gpkg",
        edits=f"{PREPARATION}/manual_edits/legacy_edits.json",
    output:
        **layer_files(AIRPORT_ROUTES),
    params:
        network=layer_template(AIRPORT_ROUTES),
    shell:
        """
        python {input.script:q} --locations {input.locations:q} \
            --flows {input.flows:q} --ourairports {input.ourairports:q} \
            --legacy-edits {input.edits:q} --scope {input.scope:q} \
            --boundaries {input.boundaries:q} --output-network "{params.network}"
        """


rule airports_data_cleaning:
    """Rebuild airport route geometries and attach origin/destination ISO3."""
    input:
        script=f"{PREPROCESS}/airports_data_cleaning.py",
        **layer_files(AIRPORT_ROUTES, "routes_"),
    output:
        **layer_files(AIRPORT_CLEANED),
    params:
        routes=layer_template(AIRPORT_ROUTES),
        network=layer_template(AIRPORT_CLEANED),
    shell:
        """
        python "{input.script}" \
            --airport-network "{params.routes}" \
            --output-network "{params.network}"
        """


rule ourairports_data_layer:
    """Filter the OurAirports layer to the airports in the network."""
    input:
        script=f"{PREPROCESS}/ourairports_data_layer.py",
        ourairports=f"{INCOMING}/airports/africa_airports_ourairport.gpkg",
        **layer_files(AIRPORT_CLEANED, "cleaned_"),
    output:
        ourairports=f"{DATA}/infrastructure/africa_airport_ourairport.gpkg",
        **layer_files(AIRPORT_IATA),
    params:
        cleaned=layer_template(AIRPORT_CLEANED),
        network=layer_template(AIRPORT_IATA),
    shell:
        """
        python "{input.script}" \
            --ourairports "{input.ourairports}" \
            --airport-network "{params.cleaned}" \
            --output-ourairports "{output.ourairports}" \
            --output-network "{params.network}"
        """


# ---------------------------------------------------------------------------
# inland waterways
# ---------------------------------------------------------------------------


rule iww_rivers:
    """Build the river topology once, independently of port and routing edits."""
    input:
        utils="src/aftdb/utils.py",
        script=f"{PREPROCESS}/iww_rivers.py",
        helper="src/aftdb/iww.py",
        waterways=f"{DATA}/osm/africa_waterways.geoparquet",
    output:
        edges=f"{DATA}/iww/africa_river_edges.geoparquet",
        nodes=f"{DATA}/iww/africa_river_nodes.geoparquet",
        report=f"{RESULTS}/iww-waterways.json",
    threads: 8
    resources:
        mem_mb=32000,
    shell:
        """
        RAYON_NUM_THREADS={threads} python -u {input.script:q} --waterways {input.waterways:q} \
            --output-river-edges {output.edges:q} --output-river-nodes {output.nodes:q} \
            --output-report {output.report:q}
        """


rule iww_ports:
    """Attach port locations and known lake connections to the rivers."""
    input:
        utils="src/aftdb/utils.py",
        script=f"{PREPROCESS}/iww_ports.py",
        helper="src/aftdb/iww.py",
        river_edges=f"{DATA}/iww/africa_river_edges.geoparquet",
        ports=f"{PREPARATION}/IWW_ports/africa_IWW_ports.xlsx",
    output:
        edges=f"{DATA}/iww/africa_network_edges.geoparquet",
        nodes=f"{DATA}/iww/africa_network_nodes.geoparquet",
    threads: 4
    resources:
        mem_mb=16000,
    shell:
        """
        RAYON_NUM_THREADS={threads} python -u {input.script:q} --river-edges {input.river_edges:q} \
            --iww-ports {input.ports:q} --output-network-edges {output.edges:q} \
            --output-network-nodes {output.nodes:q}
        """


rule africa_inland_waterways:
    """Retain the river and lake routes connecting ports."""
    input:
        utils="src/aftdb/utils.py",
        script=f"{PREPROCESS}/africa_inland_waterways.py",
        helper="src/aftdb/iww.py",
        edges=f"{DATA}/iww/africa_network_edges.geoparquet",
        nodes=f"{DATA}/iww/africa_network_nodes.geoparquet",
        africa_adm0=AFRICA_ADM0,
    output:
        network=f"{DATA}/infrastructure/africa_iww_network_uncurated.gpkg",
    resources:
        mem_mb=8000,
    shell:
        """
        python -u {input.script:q} --network-edges {input.edges:q} --network-nodes {input.nodes:q} \
            --africa-adm0 {input.africa_adm0:q} --output-network {output.network:q}
        """


# ---------------------------------------------------------------------------
# multi-modal links and finishing passes
# ---------------------------------------------------------------------------


rule multi_modal_edges_creation:
    """Create the inter-modal links between sea, IWW, rail, air and road."""
    input:
        utils="src/aftdb/utils.py",
        script=f"{PREPROCESS}/multi_modal_edges_creation.py",
        **layer_files(AIRPORT_ANCHORED, "airports_"),
        **layer_files(MARITIME_AFRICA_PORTWATCH, "maritime_"),
        iww=f"{DATA}/infrastructure/africa_iww_network.gpkg",
        railways=f"{DATA}/infrastructure/africa_railways_network.gpkg",
        road_nodes=ROADS_CORE.format(layer="nodes"),
        access_links=f"{DATA}/infrastructure/africa_facility_access_links.gpkg",
    output:
        **layer_files(MULTIMODAL_LINKS, layers=("edges",)),
    params:
        airports=layer_template(AIRPORT_ANCHORED),
        maritime=layer_template(MARITIME_AFRICA_PORTWATCH),
        multimodal=layer_template(MULTIMODAL_LINKS),
    shell:
        """
        python "{input.script}" \
            --airports "{params.airports}" \
            --maritime "{params.maritime}" \
            --iww "{input.iww}" \
            --railways "{input.railways}" \
            --road-nodes "{input.road_nodes}" \
            --access-links "{input.access_links}" \
            --output-multimodal "{params.multimodal}"
        """


rule source_column:
    """Add the data-source citation column to every published network layer."""
    input:
        script=f"{PREPROCESS}/source_column.py",
        edits=f"{PREPARATION}/manual_edits/legacy_edits.json",
        **layer_files(MARITIME_AFRICA_PORTWATCH, "maritime_"),
        **layer_files(AIRPORT_ANCHORED, "airports_"),
        **layer_files(MULTIMODAL_LINKS, "multimodal_", layers=("edges",)),
        railways=f"{DATA}/infrastructure/africa_railways_network.gpkg",
        iww=f"{DATA}/infrastructure/africa_iww_network.gpkg",
    output:
        maritime=f"{DATA}/infrastructure/africa_maritime_network_withsources.gpkg",
        airports=f"{DATA}/infrastructure/africa_airport_network_withsources.gpkg",
        multimodal=f"{DATA}/infrastructure/africa_multimodal_withsources.gpkg",
        railways=f"{DATA}/infrastructure/africa_railways_network_withsources.gpkg",
        iww=f"{DATA}/infrastructure/africa_iww_network_withsources.gpkg",
    params:
        maritime=layer_template(MARITIME_AFRICA_PORTWATCH),
        airports=layer_template(AIRPORT_ANCHORED),
        multimodal=layer_template(MULTIMODAL_LINKS),
    resources:
        mem_mb=24000,
    shell:
        """
        python "{input.script}" \
            --legacy-edits {input.edits:q} \
            --maritime "{params.maritime}" \
            --airports "{params.airports}" \
            --multimodal "{params.multimodal}" \
            --railways "{input.railways}" \
            --iww "{input.iww}" \
            --output-maritime "{output.maritime}" \
            --output-airports "{output.airports}" \
            --output-multimodal "{output.multimodal}" \
            --output-railways "{output.railways}" \
            --output-iww "{output.iww}"
        """
