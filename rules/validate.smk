"""Compare the database against reference datasets.

Matching rail facilities to independently mapped locations, and comparing road
surface and length against the HeiGIT road surface dataset, the CIA factbook
and other published figures.
"""


rule google_api_matches:
    """Match rail facilities against mines, ports, airports and Google places."""
    input:
        script=f"{PREPROCESS}/google_api_matches.py",
        rail_network=f"{DATA}/infrastructure/africa_railways_network.gpkg",
        google_points=f"{INCOMING}/africa-station-google-points/stations_with_google_api_points.csv",
        global_mines=f"{INCOMING}/tang_2023_mines/74548 mine polygons/74548_projected.shp",
        usgs_facilities=(
            f"{INCOMING}/usgs_2021_africa/a. Africa_GIS Shapefiles/"
            "AFR_Mineral_Facilities.shp/AFR_Mineral_Facilities.shp"
        ),
        airports=f"{DATA}/infrastructure/africa_airport_network.gpkg",
        maritime=f"{DATA}/infrastructure/africa_maritime_network.gpkg",
        iww=f"{DATA}/infrastructure/africa_iww_network.gpkg",
        previous_matches=f"{RESULTS}/africa-station-google-points/location_proximity_final.gpkg",
    output:
        matches=f"{INCOMING}/africa-station-google-points/location_proximity_final.gpkg",
    shell:
        """
        python "{input.script}" \
            --rail-network "{input.rail_network}" \
            --google-points "{input.google_points}" \
            --global-mines "{input.global_mines}" \
            --usgs-facilities "{input.usgs_facilities}" \
            --airports "{input.airports}" \
            --maritime "{input.maritime}" \
            --iww "{input.iww}" \
            --previous-matches "{input.previous_matches}" \
            --output-matches "{output.matches}"
        """


rule plot_rail_facility_proximity:
    """Histogram of rail facility distances to matched reference locations."""
    input:
        script=f"{PLOT}/rail_location_proximity_plot.py",
        matches=f"{RESULTS}/africa-station-google-points/location_proximity_final.gpkg",
    output:
        figure=f"{FIGURES}/rail_facility_proximity.png",
    shell:
        """
        python "{input.script}" \
            --matches "{input.matches}" \
            --output-figure "{output.figure}"
        """


rule merge_heigit_data:
    """Merge the per-country HeiGIT road surface GeoPackages into one file.

    NOTE: review this after PR #4 with work by ruojing227-tech
    """
    input:
        script=f"{PREPROCESS}/merge_heigit_data.py",
        # The script reads all heigit_*_roadsurface_lines.gpkg in this folder.
        heigit_folder=f"{INCOMING}/Randhawaetal_2025_Locations",
    output:
        merged=f"{DATA}/infrastructure/validation_file_merge.geoparquet",
    shell:
        """
        python "{input.script}" \
            --heigit-folder "{input.heigit_folder}" \
            --output-merged "{output.merged}"
        """


rule heigit_check:
    """Compare database road surfaces against the merged HeiGIT dataset.

    NOTE: review this after PR #4 with work by ruojing227-tech
    """
    input:
        script=f"{PREPROCESS}/heigit_check.py",
        database_lines=f"{DATA}/infrastructure/africa_roads_edges.geoparquet",
        heigit_lines=f"{DATA}/infrastructure/validation_file_merge.geoparquet",
        boundaries=f"{DATA}/admin_boundaries/gadm36_levels_gpkg/gadm36_levels_continents.gpkg",
    output:
        merged=f"{RESULTS}/merged_validation_datasets.parquet",
        pivot=f"{RESULTS}/merged_validation_datasets.csv",
        pivot_corrected=f"{RESULTS}/merged_validation_datasets_corrected.csv",
    shell:
        """
        python "{input.script}" \
            --database-lines "{input.database_lines}" \
            --heigit-lines "{input.heigit_lines}" \
            --boundaries "{input.boundaries}" \
            --output-merged "{output.merged}" \
            --output-pivot "{output.pivot}" \
            --output-pivot-corrected "{output.pivot_corrected}"
        """


rule roads_validation_comparison:
    """Clip database and HeiGIT roads by country and compare paved lengths."""
    input:
        script=f"{PREPROCESS}/roads_validation_comparison.py",
        database_lines=f"{DATA}/infrastructure/africa_roads_edges_FINAL_last.geoparquet",
        boundaries=f"{DATA}/admin_boundaries/gadm36_levels_gpkg/gadm36_levels_continents.gpkg",
        # One HeiGIT file per country is read, if present, from this folder.
        heigit_folder=f"{INCOMING}/Randhawaetal_2025_Locations",
    output:
        merged=f"{DATA}/infrastructure/merged_validation_datasets.parquet",
        pivot=f"{DATA}/infrastructure/merged_validation_datasets.csv",
        counts=f"{DATA}/infrastructure/merged_validation_datasets_counts.csv",
    shell:
        """
        python "{input.script}" \
            --database-lines "{input.database_lines}" \
            --boundaries "{input.boundaries}" \
            --heigit-folder "{input.heigit_folder}" \
            --output-merged "{output.merged}" \
            --output-pivot "{output.pivot}" \
            --output-counts "{output.counts}"
        """


rule plot_heigit_bar_charts:
    """Bar charts comparing this database against HeiGIT and rail references."""
    input:
        script=f"{PLOT}/heigit_bar_charts.py",
        validation=f"{RESULTS}/merged_validation_datasets_corrected.csv",
        country_codes=f"{DATA}/admin_boundaries/country_codes.xlsx",
        rails=f"{RESULTS}/rails.xlsx",
    output:
        comparison=f"{FIGURES}/heigit_comparison.png",
        differences_csv=f"{RESULTS}/merged_validation_datasets_differences.csv",
        differences=f"{FIGURES}/heigit_difference.png",
        rail_comparisons=f"{FIGURES}/rail_comparisons.png",
    shell:
        """
        python "{input.script}" \
            --validation "{input.validation}" \
            --country-codes "{input.country_codes}" \
            --rails "{input.rails}" \
            --output-comparison "{output.comparison}" \
            --output-differences-csv "{output.differences_csv}" \
            --output-differences "{output.differences}" \
            --output-rail-comparisons "{output.rail_comparisons}"
        """


rule port_maps_validation:
    """Cluster-compare the maritime port database against CIA port counts."""
    input:
        script=f"{MAPS_AND_STATS}/validation.py",
        ports=f"{DATA}/Validation sets/ports.csv",
    output:
        clusters=f"{DATA}/Validation sets/port_cluster_comparison_k3.csv",
    shell:
        """
        python "{input.script}" \
            --ports "{input.ports}" \
            --output-clusters "{output.clusters}"
        """


rule plot_multi_modal_proximity:
    """Histogram of multi-modal link lengths by connection type."""
    input:
        script=f"{PLOT}/multi_proximity_plot.py",
        multimodal=f"{DATA}/infrastructure/africa_multimodal.gpkg",
    output:
        figure=f"{FIGURES}/multi_modal_proximity.png",
    shell:
        """
        python "{input.script}" \
            --multimodal "{input.multimodal}" \
            --output-figure "{output.figure}"
        """


rule check_road_corridors:
    """Check every corridor waypoint pair: near snaps, distinct nodes, one component."""
    input:
        script="tools/check_road_corridors.py",
        nodes=[
            f"{DATA}/infrastructure/africa_roads_nodes_{suffix}.geoparquet"
            for suffix in (
                "withcorridors",
                "PROVA_Lobito_corridor",
                "PROVA_MDG_corridor",
                "PROVA_NS_corridor",
                "PROVA_TA_corridor",
                "PROVA_TSH_corridor",
            )
        ],
        final=f"{DATA}/infrastructure/africa_roads_nodes_FINAL.geoparquet",
        authored_edits="manual_edits/authored_edits.json",
    output:
        summary=f"{RESULTS}/road-corridor-connectivity.json",
        legs=f"{RESULTS}/road-corridor-legs.csv",
    params:
        waypoints=f"{PREPARATION}/corridors",
        infrastructure=f"{DATA}/infrastructure",
    shell:
        """
        python "{input.script}" \
            --waypoints-dir "{params.waypoints}" \
            --infrastructure "{params.infrastructure}" \
            --output-json "{output.summary}" \
            --output-legs "{output.legs}" \
            --authored-edits "{input.authored_edits}"
        """
