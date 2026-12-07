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
    """Extract airport (aeroway) and port areas from the Africa OSM PBF extract."""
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


rule osm_road_references:
    """Cache shared OSM references independently of geometry conversion."""
    input:
        script=f"{PREPROCESS}/osm_road_references.py",
        helper="src/aftdb/osm.py",
        pbf=f"{INCOMING}/osm/africa-roads-{OSM_SNAPSHOT}.osm.pbf",
    output:
        references=f"{DATA}/road_topology/shared_nodes.parquet",
        info=f"{DATA}/road_topology/reference_counts.json",
    resources:
        mem_mb=64000,
    shell:
        """
        python -u {input.script:q} --pbf {input.pbf:q} \
            --output-references {output.references:q} --output-info {output.info:q}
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


rule osm_road_network:
    """Build the initial road topology from the configured OSM snapshot."""
    input:
        script=f"{PREPROCESS}/osm_road_network.py",
        helper="src/aftdb/osm.py",
        references=f"{DATA}/road_topology/shared_nodes.parquet",
        pbf=f"{INCOMING}/osm/africa-roads-{OSM_SNAPSHOT}.osm.pbf",
        countries=AFRICA_ADM0,
    output:
        edges=temp(f"{INCOMING}/africa_roads/edges_with_topology.gpq"),
        nodes=temp(f"{INCOMING}/africa_roads/nodes_with_topology.gpq"),
    threads: 8
    resources:
        mem_mb=32000,
    shell:
        """
        RAYON_NUM_THREADS=1 python {input.script:q} --pbf {input.pbf:q} --countries {input.countries:q} \
            --references {input.references:q} --processes {threads} \
            --output-edges {output.edges:q} --output-nodes {output.nodes:q}
        """


rule road_country_codes:
    """Normalize administrative country labels before connecting transport modes."""
    input:
        script=f"{PREPROCESS}/road_country_codes.py",
        edges=f"{INCOMING}/africa_roads/edges_with_topology.gpq",
        nodes=f"{INCOMING}/africa_roads/nodes_with_topology.gpq",
    output:
        edges=f"{DATA}/road_topology/edges.parquet",
        nodes=f"{DATA}/road_topology/nodes.parquet",
    resources:
        mem_mb=2000,
    shell:
        """
        python {input.script:q} --edges {input.edges:q} --nodes {input.nodes:q} \
            --output-edges {output.edges:q} --output-nodes {output.nodes:q}
        """


rule road_country_cache:
    """Create bounded-size country inputs for road connectivity processing."""
    input:
        script=f"{PREPROCESS}/road_country_cache.py",
        edges=f"{DATA}/road_topology/edges.parquet",
        nodes=f"{DATA}/road_topology/nodes.parquet",
    output:
        cache=directory(f"{DATA}/road_topology/countries"),
    resources:
        mem_mb=20000,
    shell:
        """
        python {input.script:q} --edges {input.edges:q} --nodes {input.nodes:q} \
            --output-directory {output.cache:q}
        """


rule road_connectivity:
    """Connect points of interest to the OSM road network (README step 1-5).

    NOTE: This is the rule that creates the filtered out road network from the
    open-GIRA extract. Maybe we do not need this and it is better to just
    retain the big network. Check inputs - are we creating multimodal edges
    here or just ensuring the road network retains edges to route to other
    points of interest. May be a general task to extract?
    """
    input:
        utils="src/aftdb/utils.py",
        script=f"{PREPROCESS}/road_connectivity.py",
        population=f"{PREPARATION}/admin_boundaries/un_pop_df.gpkg",
        **layer_files(AIRPORT_IATA, "airports_"),
        **layer_files(MARITIME_AFRICA_PORTWATCH, "maritime_"),
        iww=f"{DATA}/infrastructure/africa_iww_network.gpkg",
        railways=f"{DATA}/infrastructure/africa_railways_network.gpkg",
        road_edges=f"{DATA}/road_topology/edges.parquet",
        road_nodes=f"{DATA}/road_topology/nodes.parquet",
        country_cache=f"{DATA}/road_topology/countries",
    output:
        nodes=f"{DATA}/infrastructure/africa_roads_nodes.geoparquet",
        edges=f"{DATA}/infrastructure/africa_roads_edges.geoparquet",
        main_roads=f"{INCOMING}/africa_roads/africa_main_roads.gpkg",
    resources:
        mem_mb=48000,
    params:
        airports=layer_template(AIRPORT_IATA),
        maritime=layer_template(MARITIME_AFRICA_PORTWATCH),
    shell:
        """
        python "{input.script}" \
            --population "{input.population}" \
            --airports "{params.airports}" \
            --maritime "{params.maritime}" \
            --iww "{input.iww}" \
            --railways "{input.railways}" \
            --road-edges "{input.road_edges}" \
            --road-nodes "{input.road_nodes}" \
            --road-country-cache "{input.country_cache}" \
            --output-nodes "{output.nodes}" \
            --output-edges "{output.edges}" \
            --output-main-roads "{output.main_roads}"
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
        road_edges=f"{DATA}/infrastructure/africa_roads_edges.geoparquet",
        road_nodes=f"{DATA}/infrastructure/africa_roads_nodes.geoparquet",
        country_cache=f"{DATA}/road_topology/countries",
        boundaries=AFRICA_ADM0,
    output:
        **layer_files(AIRPORT_ANCHORED, "airports_"),
        road_edges=f"{DATA}/infrastructure/africa_roads_edges_access.geoparquet",
        road_nodes=f"{DATA}/infrastructure/africa_roads_nodes_access.geoparquet",
        links=f"{DATA}/infrastructure/africa_facility_access_links.gpkg",
        anchors=f"{RESULTS}/facility-anchors.csv",
        review=f"{RESULTS}/port-anchor-review.csv",
    resources:
        mem_mb=32000,
    params:
        airports=layer_template(AIRPORT_IATA),
        maritime=layer_template(MARITIME_AFRICA_PORTWATCH),
        output_airports=layer_template(AIRPORT_ANCHORED),
    shell:
        """
        python {input.script:q} --airports "{params.airports}" --maritime "{params.maritime}" \
            --iww {input.iww:q} --areas {input.areas:q} --port-recipe {input.port_recipe:q} \
            --road-edges {input.road_edges:q} --road-nodes {input.road_nodes:q} \
            --country-cache {input.country_cache:q} --boundaries {input.boundaries:q} \
            --output-airports "{params.output_airports}" \
            --output-road-edges {output.road_edges:q} --output-road-nodes {output.road_nodes:q} \
            --output-links {output.links:q} --output-anchors {output.anchors:q} \
            --output-port-review {output.review:q}
        """


rule road_corridors_primary_roads:
    """Route the named road corridors on the full topology and merge the routes.

    NOTE: simplify this and following rules to add corridor names based
    on shortest-paths over start and end points.
    """
    input:
        utils="src/aftdb/utils.py",
        script=f"{PREPROCESS}/road_corridors_primary_roads.py",
        helper="src/aftdb/corridors.py",
        road_edges=f"{DATA}/infrastructure/africa_roads_edges_access.geoparquet",
        road_nodes=f"{DATA}/infrastructure/africa_roads_nodes_access.geoparquet",
        corridors=f"{PREPARATION}/corridors/road_corridors.xlsx",
        country_cache=f"{DATA}/road_topology/countries",
        boundaries=AFRICA_ADM0,
        authored_edits="manual_edits/authored_edits.json",
    output:
        nodes=f"{DATA}/infrastructure/africa_roads_nodes_withcorridors.geoparquet",
        edges=f"{DATA}/infrastructure/africa_roads_edges_withcorridors.geoparquet",
        legs=f"{RESULTS}/road-corridor-primary-routing.csv",
    resources:
        mem_mb=24000,
    shell:
        """
        python "{input.script}" \
            --road-edges "{input.road_edges}" \
            --road-nodes "{input.road_nodes}" \
            --corridors "{input.corridors}" \
            --country-cache "{input.country_cache}" \
            --boundaries "{input.boundaries}" \
            --authored-edits "{input.authored_edits}" \
            --output-nodes "{output.nodes}" \
            --output-edges "{output.edges}" \
            --output-legs "{output.legs}"
        """


CORRIDOR_COUNTRIES = {
    "Lobito": ["AGO", "COD", "ZMB"],
    "TA": ["TUN", "DZA"],
    "TSH": ["NGA", "NER", "TCD"],
    "NS": ["ZMB", "MWI"],
    "MDG": ["MDG"],
}


rule road_corridors_ns_corridor:
    """Generate each supplementary corridor from its source waypoints."""
    input:
        utils="src/aftdb/utils.py",
        script=f"{PREPROCESS}/road_corridors_NS_corridor.py",
        road_edges=f"{DATA}/road_topology/edges.parquet",
        road_nodes=f"{DATA}/road_topology/nodes.parquet",
        corridor=f"{PREPARATION}/corridors/{{corridor}}_corridor.xlsx",
    output:
        nodes=f"{DATA}/infrastructure/africa_roads_nodes_PROVA_{{corridor}}_corridor.geoparquet",
        edges=f"{DATA}/infrastructure/africa_roads_edges_PROVA_{{corridor}}_corridor.geoparquet",
    wildcard_constraints:
        corridor="Lobito|TA|TSH|NS|MDG",
    params:
        countries=lambda wildcards: " ".join(
            "--country " + code for code in CORRIDOR_COUNTRIES[wildcards.corridor]
        ),
    resources:
        mem_mb=8000,
    shell:
        """
        python {input.script:q} --road-edges {input.road_edges:q} \
            --road-nodes {input.road_nodes:q} --corridor {input.corridor:q} \
            {params.countries} --output-nodes {output.nodes:q} \
            --output-edges {output.edges:q}
        """


rule road_adjustments:
    """Merge corridor extracts, preserving the network before column cleanup."""
    input:
        utils="src/aftdb/utils.py",
        script=f"{PREPROCESS}/RoadAdjustments.py",
        lobito_edges=f"{DATA}/infrastructure/africa_roads_edges_PROVA_Lobito_corridor.geoparquet",
        ta_edges=f"{DATA}/infrastructure/africa_roads_edges_PROVA_TA_corridor.geoparquet",
        tsh_edges=f"{DATA}/infrastructure/africa_roads_edges_PROVA_TSH_corridor.geoparquet",
        ns_edges=f"{DATA}/infrastructure/africa_roads_edges_PROVA_NS_corridor.geoparquet",
        mdg_edges=f"{DATA}/infrastructure/africa_roads_edges_PROVA_MDG_corridor.geoparquet",
        road_edges=f"{DATA}/infrastructure/africa_roads_edges_withcorridors.geoparquet",
        road_nodes=f"{DATA}/infrastructure/africa_roads_nodes_withcorridors.geoparquet",
        original_nodes=f"{DATA}/road_topology/nodes.parquet",
    output:
        nodes=f"{DATA}/infrastructure/africa_roads_nodes_FINAL.geoparquet",
        edges=f"{DATA}/infrastructure/africa_roads_edges_FINAL.geoparquet",
        network=f"{DATA}/infrastructure/africa_roads_network_adjusted.gpkg",
    resources:
        mem_mb=16000,
    shell:
        """
        python "{input.script}" \
            --lobito-edges "{input.lobito_edges}" \
            --ta-edges "{input.ta_edges}" \
            --tsh-edges "{input.tsh_edges}" \
            --ns-edges "{input.ns_edges}" \
            --mdg-edges "{input.mdg_edges}" \
            --road-edges "{input.road_edges}" \
            --road-nodes "{input.road_nodes}" \
            --additional-road-nodes "{input.original_nodes}" \
            --output-nodes "{output.nodes}" \
            --output-edges "{output.edges}" \
            --output-network "{output.network}"
        """


rule costs_columns:
    """Tidy road columns into separate intermediate files."""
    input:
        script=f"{PREPROCESS}/costs_columns.py",
        nodes=f"{DATA}/infrastructure/africa_roads_nodes_FINAL.geoparquet",
        edges=f"{DATA}/infrastructure/africa_roads_edges_FINAL.geoparquet",
    output:
        nodes=f"{DATA}/infrastructure/africa_roads_nodes_cleaned.geoparquet",
        edges=f"{DATA}/infrastructure/africa_roads_edges_cleaned.geoparquet",
        network=f"{DATA}/infrastructure/africa_roads_network_cleaned.gpkg",
    resources:
        mem_mb=16000,
    shell:
        """
        python "{input.script}" \
            --nodes "{input.nodes}" \
            --edges "{input.edges}" \
            --output-nodes "{output.nodes}" \
            --output-edges "{output.edges}" \
            --output-network "{output.network}"
        """


rule road_processing:
    """Infer paved status, surface material and asset type; price each road edge."""
    input:
        script=f"{PREPROCESS}/road_processing.py",
        helper="src/aftdb/costs.py",
        edges=f"{DATA}/infrastructure/africa_roads_edges_cleaned.geoparquet",
        nodes=f"{DATA}/infrastructure/africa_roads_nodes_cleaned.geoparquet",
        costs=f"{PREPARATION}/costs/Roads_Costs.xlsx",
        parameters="cost_parameters.json",
    output:
        edges=f"{DATA}/infrastructure/africa_roads_edges_FINAL_last.geoparquet",
        network=f"{DATA}/infrastructure/africa_roads_network.gpkg",
    resources:
        mem_mb=16000,
    shell:
        """
        python "{input.script}" \
            --nodes "{input.nodes}" \
            --edges "{input.edges}" \
            --costs "{input.costs}" \
            --parameters "{input.parameters}" \
            --output-edges "{output.edges}" \
            --output-network "{output.network}"
        """


rule corridors_costs:
    """Estimate replacement, upgrade and maintenance costs per road corridor."""
    input:
        script=f"{PREPROCESS}/corridors_costs.py",
        helper="src/aftdb/costs.py",
        parameters="cost_parameters.json",
        road_network=f"{DATA}/infrastructure/africa_roads_network.gpkg",
        costs=f"{PREPARATION}/costs/Roads_Costs.xlsx",
    output:
        merged_costs=f"{DATA}/infrastructure/merged_costs_data.csv",
        corridor_costs=f"{DATA}/infrastructure/africa_corridors_costs.csv",
    shell:
        """
        python "{input.script}" \
            --road-network "{input.road_network}" \
            --parameters "{input.parameters}" \
            --costs "{input.costs}" \
            --output-merged-costs "{output.merged_costs}" \
            --output-corridor-costs "{output.corridor_costs}"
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
        road_nodes=f"{DATA}/infrastructure/africa_roads_nodes_FINAL.geoparquet",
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
        roads=f"{DATA}/infrastructure/africa_roads_network.gpkg",
        railways=f"{DATA}/infrastructure/africa_railways_network.gpkg",
        iww=f"{DATA}/infrastructure/africa_iww_network.gpkg",
    output:
        maritime=f"{DATA}/infrastructure/africa_maritime_network_withsources.gpkg",
        airports=f"{DATA}/infrastructure/africa_airport_network_withsources.gpkg",
        multimodal=f"{DATA}/infrastructure/africa_multimodal_withsources.gpkg",
        roads=f"{DATA}/infrastructure/africa_roads_network_withsources.gpkg",
        railways=f"{DATA}/infrastructure/africa_railways_network_withsources.gpkg",
        iww=f"{DATA}/infrastructure/africa_iww_network_withsources.gpkg",
    params:
        maritime=layer_template(MARITIME_AFRICA_PORTWATCH),
        airports=layer_template(AIRPORT_ANCHORED),
        multimodal=layer_template(MULTIMODAL_LINKS),
        osm_snapshot=OSM_SNAPSHOT,
    resources:
        mem_mb=24000,
    shell:
        """
        python "{input.script}" \
            --osm-snapshot "{params.osm_snapshot}" \
            --legacy-edits {input.edits:q} \
            --maritime "{params.maritime}" \
            --airports "{params.airports}" \
            --multimodal "{params.multimodal}" \
            --roads "{input.roads}" \
            --railways "{input.railways}" \
            --iww "{input.iww}" \
            --output-maritime "{output.maritime}" \
            --output-airports "{output.airports}" \
            --output-multimodal "{output.multimodal}" \
            --output-roads "{output.roads}" \
            --output-railways "{output.railways}" \
            --output-iww "{output.iww}"
        """
