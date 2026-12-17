"""Compare the database against reference datasets.

Road surface: OSM tags against HeiGIT's Planet (PlanetScope) and Mapillary
surface classifications.
"""


rule road_surface_comparison:
    """Compare road surface classes from OSM, Planet 2024 and Mapillary
    (HeiGIT), per country and road class, on both road layers."""
    input:
        script=f"{PREPROCESS}/road_surface_comparison.py",
        road_edges=f"{DATA}/roads/africa_roads_edges",
        mapillary=MAPILLARY_SURFACE_MANIFEST,
    output:
        table=f"{RESULTS}/road-surface-comparison.csv",
        countries=f"{RESULTS}/road-surface-comparison-countries.csv",
        figure=f"{FIGURES}/road_surface_comparison.png",
    resources:
        mem_mb=32000,
    shell:
        """
        python {input.script:q} --road-edges {input.road_edges:q} --mapillary-manifest {input.mapillary:q} \
            --output-table {output.table:q} --output-countries {output.countries:q} \
            --output-figure {output.figure:q}
        """


rule plot_multi_modal_proximity:
    """Histogram of multi-modal link lengths by connection type."""
    input:
        script=f"{PLOT}/multi_proximity_plot.py",
        multimodal=f"{DATA}/infrastructure/africa_multimodal_withsources.gpkg",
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
        nodes=ROADS_CORE.format(layer="nodes"),
        workbooks=CORRIDOR_WORKBOOKS,
        authored_edits="manual_edits/authored_edits.json",
    output:
        summary=f"{RESULTS}/road-corridor-connectivity.json",
        legs=f"{RESULTS}/road-corridor-legs.csv",
    params:
        waypoints=f"{PREPARATION}/corridors",
    shell:
        """
        python "{input.script}" \
            --waypoints-dir "{params.waypoints}" \
            --road-nodes "{input.nodes}" \
            --output-json "{output.summary}" \
            --output-legs "{output.legs}" \
            --authored-edits "{input.authored_edits}"
        """
