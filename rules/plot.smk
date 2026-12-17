"""Map and chart the database
"""


rule plot_airports:
    """Map airports sized by total annual seats."""
    input:
        script=f"{PLOT}/africa_maps_airports.py",
        airports=f"{DATA}/infrastructure/africa_airport_network_withsources.gpkg",
        countries=BASEMAP_COUNTRIES,
        lakes=BASEMAP_LAKES,
    output:
        figure=f"{FIGURES}/airports.png",
    shell:
        """
        python "{input.script}" \
            --airports "{input.airports}" \
            --countries "{input.countries}" \
            --lakes "{input.lakes}" \
            --output-figure "{output.figure}"
        """


rule plot_ports_and_iww:
    """Map maritime ports, inland ports and their routes."""
    input:
        script=f"{PLOT}/africa_maps_ports.py",
        maritime=f"{DATA}/infrastructure/africa_maritime_network_withsources.gpkg",
        iww=f"{DATA}/infrastructure/africa_iww_network.gpkg",
        countries=BASEMAP_COUNTRIES,
        lakes=BASEMAP_LAKES,
        ccg_countries=COUNTRY_CODES,
    output:
        figure=f"{FIGURES}/IWW_and_ports.png",
    shell:
        """
        python "{input.script}" \
            --maritime "{input.maritime}" \
            --iww "{input.iww}" \
            --countries "{input.countries}" \
            --lakes "{input.lakes}" \
            --ccg-countries "{input.ccg_countries}" \
            --output-figure "{output.figure}"
        """


rule plot_ports_bubble:
    """Map maritime and inland ports as proportional bubbles."""
    input:
        script=f"{PLOT}/africa_maps_ports_bubble.py",
        maritime=f"{DATA}/infrastructure/africa_maritime_network_withsources.gpkg",
        iww=f"{DATA}/infrastructure/africa_iww_network.gpkg",
        countries=BASEMAP_COUNTRIES,
        lakes=BASEMAP_LAKES,
    output:
        figure=f"{FIGURES}/ports_with_edges_last.png",
    shell:
        """
        python "{input.script}" \
            --maritime "{input.maritime}" \
            --iww "{input.iww}" \
            --countries "{input.countries}" \
            --lakes "{input.lakes}" \
            --output-figure "{output.figure}"
        """


rule plot_rails_gauge:
    """Map the railway network coloured by gauge."""
    input:
        script=f"{PLOT}/africa_maps_rails.py",
        railways=f"{DATA}/infrastructure/africa_railways_network.gpkg",
        countries=BASEMAP_COUNTRIES,
        lakes=BASEMAP_LAKES,
    output:
        figure=f"{FIGURES}/rail_test_gauge.png",
    shell:
        """
        python "{input.script}" \
            --railways "{input.railways}" \
            --countries "{input.countries}" \
            --lakes "{input.lakes}" \
            --output-figure "{output.figure}"
        """


rule plot_rails_facilities:
    """Map railway stations by facility type."""
    input:
        script=f"{PLOT}/africa_maps_rails_facilities.py",
        railways=f"{DATA}/infrastructure/africa_railways_network.gpkg",
        countries=BASEMAP_COUNTRIES,
        lakes=BASEMAP_LAKES,
    output:
        figure=f"{FIGURES}/rail_test_facility.png",
    shell:
        """
        python "{input.script}" \
            --railways "{input.railways}" \
            --countries "{input.countries}" \
            --lakes "{input.lakes}" \
            --output-figure "{output.figure}"
        """


rule plot_roads_typology:
    """Map the road network coloured by highway typology."""
    input:
        script=f"{PLOT}/africa_maps_roads.py",
        road_edges=ROADS_CORE.format(layer="edges"),
        countries=BASEMAP_COUNTRIES,
        lakes=BASEMAP_LAKES,
    output:
        figure=f"{FIGURES}/roads_typology2_LAST.png",
    shell:
        """
        python "{input.script}" \
            --road-edges "{input.road_edges}" \
            --countries "{input.countries}" \
            --lakes "{input.lakes}" \
            --output-figure "{output.figure}"
        """


rule plot_roads_corridors:
    """Map the road network coloured by development corridor."""
    input:
        script=f"{PLOT}/africa_maps_roads_corridors.py",
        road_edges=ROADS_CORE.format(layer="edges"),
        countries=BASEMAP_COUNTRIES,
        lakes=BASEMAP_LAKES,
    output:
        legend=f"{FIGURES}/roads_corridors_legend_LAST.png",
        figure=f"{FIGURES}/roads_corridors_LAST.png",
    shell:
        """
        python "{input.script}" \
            --road-edges "{input.road_edges}" \
            --countries "{input.countries}" \
            --lakes "{input.lakes}" \
            --output-legend "{output.legend}" \
            --output-figure "{output.figure}"
        """


# ---------------------------------------------------------------------------
# charts
# ---------------------------------------------------------------------------


rule plot_rail_histogram:
    """Stacked bar chart of railway length by country and status."""
    input:
        script=f"{PLOT}/africa_hist_rails.py",
        railways=f"{DATA}/infrastructure/africa_railways_network.gpkg",
    output:
        figure=f"{FIGURES}/rail_hist_cap_withgrid.png",
    shell:
        """
        python "{input.script}" \
            --railways "{input.railways}" \
            --output-figure "{output.figure}"
        """


rule plot_roads_histogram:
    """Stacked bar chart of road length by corridor and typology."""
    input:
        script=f"{PLOT}/africa_hist_roads.py",
        road_edges=ROADS_CORE.format(layer="edges"),
    output:
        figure=f"{FIGURES}/roads_hist_cap2_grid.png",
    shell:
        """
        python "{input.script}" \
            --road-edges "{input.road_edges}" \
            --output-figure "{output.figure}"
        """


# ---------------------------------------------------------------------------
# scripts/stats
# ---------------------------------------------------------------------------



rule maps_graphs_transport:
    """Plot the final road edges by corridor over the Africa basemap.
    """
    input:
        script=f"{MAPS_AND_STATS}/graphs_transport.py",
        road_edges=ROADS_CORE.format(layer="edges"),
        countries=BASEMAP_COUNTRIES,
        lakes=BASEMAP_LAKES,
        ccg_countries=COUNTRY_CODES,
    output:
        figure=f"{FIGURES}/roads_test.png",
    shell:
        """
        python "{input.script}" \
            --road-edges "{input.road_edges}" \
            --countries "{input.countries}" \
            --lakes "{input.lakes}" \
            --ccg-countries "{input.ccg_countries}" \
            --output-figure "{output.figure}"
        """


# ---------------------------------------------------------------------------
# review maps
# ---------------------------------------------------------------------------

TILE_CACHE = f"{INCOMING}/map_tiles"


rule plot_facility_access:
    """Close-up satellite maps of each airport, port, IWW facility and rail
    station: its OSM areas, anchor node, access links and access paths."""
    input:
        script=f"{PLOT}/facility_access_maps.py",
        anchors=f"{RESULTS}/facility-anchors.csv",
        links=f"{DATA}/infrastructure/africa_facility_access_links.gpkg",
        poi_access=ROADS_POI_ACCESS,
        road_edges=ROADS_CORE.format(layer="edges"),
        areas=f"{DATA}/osm/africa_transport_areas.geoparquet",
    output:
        maps=directory(f"{FIGURES}/facility_access"),
    threads: 8
    shell:
        """
        python {input.script:q} --anchors {input.anchors:q} --links {input.links:q} \
            --poi-access {input.poi_access:q} --road-edges {input.road_edges:q} \
            --areas {input.areas:q} --tile-cache {TILE_CACHE:q} --workers {threads} \
            --output-dir {output.maps:q}
        """


rule plot_corridor_review:
    """Before (plain length) and after (class penalty) maps of the
    supplementary corridor routes."""
    input:
        script=f"{PLOT}/corridor_route_review.py",
        review=f"{RESULTS}/road-corridor-review.gpkg",
    output:
        maps=directory(f"{FIGURES}/corridor_review"),
    shell:
        """
        python {input.script:q} --review {input.review:q} --tile-cache {TILE_CACHE:q} \
            --output-dir {output.maps:q}
        """
