import json
import os
import re

import click
import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import LineString, Point
from tqdm import tqdm

from aftdb.rail import (
    RailGraph,
    add_authored_connectors,
    clip_to_base,
    connectivity_gaps,
    delete_base_edges,
    join_dangling_ends,
    set_line_status,
)
from aftdb.utils import (
    add_iso_code,
    ckdnearest,
    components,
    convert_json_geopandas,
    create_network_from_nodes_and_edges,
    geodesic_distances,
    geodesic_lengths,
)

tqdm.pandas()


def get_line_status(x):
    if "abandon" in x:
        return "abandoned"
    else:
        return "open"


def add_attributes(dataframe, columns_attributes):
    for column_name, attribute_value in columns_attributes.items():
        dataframe[column_name] = attribute_value

    return dataframe


def restore_missing_endpoint_nodes(edges, nodes):
    """Restore omitted base-network nodes using their incident edge endpoints."""
    missing = (set(edges.source) | set(edges.target)) - set(nodes.oid)
    coordinates = {}
    for row in edges.loc[
        edges.source.isin(missing) | edges.target.isin(missing)
    ].itertuples():
        for oid, point in (
            (row.source, row.geometry.coords[0]),
            (row.target, row.geometry.coords[-1]),
        ):
            if oid not in missing:
                continue
            if (
                oid in coordinates
                and Point(coordinates[oid]).distance(Point(point)) > 1e-5
            ):
                raise ValueError(
                    f"Conflicting edge endpoint coordinates for missing rail node {oid}"
                )
            coordinates[oid] = point
    if coordinates:
        recovered = gpd.GeoDataFrame(
            [
                {"oid": oid, "geometry": Point(point)}
                for oid, point in sorted(coordinates.items())
            ],
            geometry="geometry",
            crs=nodes.crs,
        )
        nodes = gpd.GeoDataFrame(
            pd.concat([nodes, recovered], ignore_index=True),
            geometry="geometry",
            crs=nodes.crs,
        )
        print(f"Restored {len(recovered)} omitted base rail nodes from edge endpoints")
    return nodes


@click.command()
@click.option("--africa-adm0", required=True, type=click.Path(exists=True))
@click.option("--africa-railways", required=True, type=click.Path(exists=True))
@click.option("--africa-rail-nodes", required=True, type=click.Path(exists=True))
@click.option("--output-network", required=True, type=click.Path())
@click.option("--corridor-dir", required=True, type=click.Path(exists=True))
@click.option("--project-output-dir", required=True, type=click.Path())
@click.option("--authored-edits", required=True, type=click.Path(exists=True))
@click.option("--gap-report", required=True, type=click.Path())
@click.option("--join-report", required=True, type=click.Path())
@click.option("--join-threshold-m", default=300.0, show_default=True)
def main(
    africa_adm0,
    africa_railways,
    africa_rail_nodes,
    output_network,
    corridor_dir,
    project_output_dir,
    authored_edits,
    gap_report,
    join_report,
    join_threshold_m,
):
    """Build the Africa railway network from OSM and corridor project data"""
    epsg_meters = 3395  # To convert geometries to measure distances in meters
    with open(authored_edits, encoding="utf8") as fh:
        authored = json.load(fh)
    clips = {clip["line"]: clip for clip in authored.get("rail_project_clips", [])}
    base_edges_for_clips = gpd.read_file(africa_railways, layer="edges")

    # Read a number of rail network files and convert them to networks first

    # from the Africa Corridor development dataset
    rail_paths = project_output_dir
    os.makedirs(rail_paths, exist_ok=True)
    input_descriptions = [
        {
            "project_name": "Conakry-Kankan Railway",
            "points_file": None,
            "lines_file": "guinea_rail.shp",
            "points_layer": None,
            "lines_layer": None,
            "project_attributes": {
                "country": "Guinea",
                "status": "abandoned",
                "mode": "mixed",
                "gauge": 1000,
                "line": "Conakry-Kankan Railway",
            },
            "distance_threshold": 300,
        },
        {
            "project_name": "Simandou railway project",
            "points_file": "17D.1.gpkg",
            "lines_file": "17D.1.gpkg",
            "points_layer": "17d1_points",
            "lines_layer": "17d1_lines",
            "project_attributes": {
                "country": "Guinea",
                "status": "construction",
                "mode": "freight",
                "gauge": 1435,
                "line": "Simandou-Conakry Railway (or Transguinean Railway)",
            },
            "distance_threshold": 300,
        },
        {
            "project_name": "Togo Rail",
            "points_file": "togo_lines.gpkg",
            "lines_file": "togo_lines.gpkg",
            "points_layer": "nodes",
            "lines_layer": "lines",
            "project_attributes": {
                "country": "Togo",
                "status": "proposed",
                "mode": "mixed",
                "gauge": 1435,
                "line": "Lomé – Cinkassé Railway",
            },
            "distance_threshold": 300,
        },
        {
            "project_name": "Ghana Burkina Faso",
            "points_file": "Team.gpkg",
            "lines_file": "Team.gpkg",
            "points_layer": "team_points",
            "lines_layer": "team_lines",
            "project_attributes": {
                "country": "Ghana-Burkina Faso",
                "status": "construction",
                "mode": "mixed",
                "gauge": 1435,
                "line": "Tema-Ouagadougou Railway",
            },
            "distance_threshold": 300,
        },
        {
            "project_name": "Isaka Kigali Gitega Railway",
            "points_file": "isaka_kigali_gitega_lines.gpkg",
            "lines_file": "isaka_kigali_gitega_lines.gpkg",
            "points_layer": "nodes",
            "lines_layer": "lines",
            "project_attributes": {
                "country": "Tanzania-Rwanda-Burundi",
                "status": "proposed",
                "mode": "mixed",
                "gauge": 1435,
                "line": "Isaka - Kigali - Gitega Standard Gauge Railway",
            },
            "distance_threshold": 300,
        },
        {
            "project_name": "East Africa Railway",
            "points_file": "eastafrica_lines.gpkg",
            "lines_file": "eastafrica_lines.gpkg",
            "points_layer": "nodes",
            "lines_layer": "lines",
            "project_attributes": {
                "country": "Kenya-Uganda-DRC-Rwanda-Burundi-South Sudan-Ethopia",
                "status": "proposed",
                "mode": "mixed",
                "gauge": 1435,
                "line": "East Africa Standard Gauge Railway",
            },
            "distance_threshold": 1000,
        },
        {
            "project_name": "Kinshasa Ilebo Railway",
            "points_file": None,
            "lines_file": "kinsasha_rail.gpkg",
            "points_layer": None,
            "lines_layer": None,
            "project_attributes": {
                "country": "DRC",
                "status": "proposed",
                "mode": "mixed",
                "gauge": 1435,
                "line": "Kinshasa - Ilebo Railway",
            },
            "distance_threshold": 300,
        },
        {
            "project_name": "Tanzania Standard Gauge Railway",
            "points_file": "tanzania_sgr_lines.gpkg",
            "lines_file": "tanzania_sgr_lines.gpkg",
            "points_layer": "nodes",
            "lines_layer": "lines",
            "project_attributes": {
                "country": "Tanzania",
                "status": "construction",
                "mode": "mixed",
                "gauge": 1435,
                "line": "Tanzania SGR Project",
            },
            "distance_threshold": 200,
        },
        {
            "project_name": "Standard Gauge Railway",
            "points_file": None,
            "lines_file": None,
            "points_layer": "nodes",
            "lines_layer": "edges",
            "project_attributes": {
                "country": "Tanzania",
                "status": "proposed",
                "mode": "mixed",
                "gauge": 1435,
                "line": "Isaka - Kigali - Gitega Standard Gauge Railway",
            },
            "distance_threshold": 100,
        },
    ]

    processinng_step_one = True
    if processinng_step_one is True:
        for inputs in input_descriptions:
            distance_threshold = inputs["distance_threshold"]
            if inputs["points_file"] is not None:
                df_points = gpd.read_file(
                    os.path.join(corridor_dir, inputs["points_file"]),
                    layer=inputs["points_layer"],
                )
                df_points.columns = map(str.lower, df_points.columns)
            elif inputs["project_name"] == "Standard Gauge Railway":
                tza_sgr_nodes = gpd.read_file(
                    os.path.join(rail_paths, "tanzania_standard_gauge_railway.gpkg"),
                    layer="nodes",
                )
                isaka_sgr_nodes = gpd.read_file(
                    os.path.join(rail_paths, "isaka_kigali_gitega_railway.gpkg"),
                    layer="nodes",
                )
                df_points = pd.concat(
                    [tza_sgr_nodes, isaka_sgr_nodes], axis=0, ignore_index=True
                )
                df_points.drop(["node_id", "component"], axis=1, inplace=True)
                df_points.columns = map(str.lower, df_points.columns)
                df_points = gpd.GeoDataFrame(
                    df_points, geometry="geometry", crs="EPSG:4326"
                )
            else:
                df_points = inputs["points_file"]

            if inputs["project_name"] == "Standard Gauge Railway":
                tza_sgr_lines = gpd.read_file(
                    os.path.join(rail_paths, "tanzania_standard_gauge_railway.gpkg"),
                    layer="edges",
                )
                isaka_sgr_lines = gpd.read_file(
                    os.path.join(rail_paths, "isaka_kigali_gitega_railway.gpkg"),
                    layer="edges",
                )
                df_lines = pd.concat(
                    [tza_sgr_lines, isaka_sgr_lines], axis=0, ignore_index=True
                )
                df_lines.drop(
                    ["edge_id", "from_node", "to_node", "component"],
                    axis=1,
                    inplace=True,
                )
                df_lines = gpd.GeoDataFrame(
                    df_lines, geometry="geometry", crs="EPSG:4326"
                )
            else:
                df_lines = gpd.read_file(
                    os.path.join(corridor_dir, inputs["lines_file"]),
                    layer=inputs["lines_layer"],
                )

            df_lines.columns = map(str.lower, df_lines.columns)

            if inputs["project_name"] == "Conakry-Kankan Railway":
                df_lines = df_lines[df_lines["name"] == "Conakry-Kankan Railway"]
                df_lines.rename(columns={"name": "line"}, inplace=True)
                df_lines["status"] = df_lines.progress_apply(
                    lambda x: get_line_status(str(x["comments"]).lower()), axis=1
                )
                df_lines["country"] = "Guinea"
                df_lines["mode"] = np.where(
                    df_lines["type2"] == "Freight & Passenger", "mixed", "freight"
                )
                df_lines["gauge"] = 1000
                df_lines = df_lines[
                    ["country", "line", "status", "mode", "gauge", "geometry"]
                ]
            elif inputs["project_name"] in [
                "Tanzania Standard Gauge Railway",
                "Togo Rail",
                "Standard Gauge Railway",
                "Isaka Kigali Gitega Railway",
                "East Africa Railway",
            ]:
                df_lines = df_lines[
                    [
                        "country",
                        "line",
                        "status",
                        "mode",
                        "gauge",
                        "comment",
                        "geometry",
                    ]
                ]
            else:
                df_lines = add_attributes(df_lines, inputs["project_attributes"])
                df_lines = df_lines[
                    ["country", "line", "status", "mode", "gauge", "geometry"]
                ]

            for line_name in set(df_lines["line"]) & set(clips):
                selected = df_lines["line"] == line_name
                clipped = clip_to_base(
                    df_lines[selected],
                    base_edges_for_clips,
                    clips[line_name]["clip_within_m_of_base"],
                )
                print(
                    f"* Clipped {line_name} to {clipped.to_crs(epsg_meters).length.sum() / 1000:.1f} km"
                )
                df_lines = gpd.GeoDataFrame(
                    pd.concat([df_lines[~selected], clipped], ignore_index=True),
                    geometry="geometry",
                    crs=df_lines.crs,
                )

            df_crs = int(str(df_lines.crs).split(":")[1])

            network = create_network_from_nodes_and_edges(
                df_points,
                df_lines,
                "",
                geometry_precision=True,
                drop_duplicate_nodes=True,
                check_linestrings=False,
            )

            edges, nodes = components(
                network.edges,
                network.nodes,
                node_id_column="node_id",
                edge_id_column="edge_id",
                from_node_column="from_node",
                to_node_column="to_node",
            )

            edges = edges.set_crs(epsg=df_crs)
            nodes = nodes.set_crs(epsg=df_crs)
            max_edge_id = max(
                int(re.findall(r"\d+", v)[0]) for v in edges["edge_id"].values.tolist()
            )

            # Join network components which are very close
            all_components = list(set(nodes["component"].values.tolist()))
            component_dfs = []
            nodes = nodes.to_crs(epsg=epsg_meters)
            for c in range(len(all_components) - 1):
                for p in range(c + 1, len(all_components)):
                    c1 = nodes[nodes["component"] == all_components[c]][
                        ["node_id", "geometry"]
                    ]
                    c2 = nodes[nodes["component"] == all_components[p]][
                        ["node_id", "geometry"]
                    ]
                    distances = ckdnearest(c1, c2)
                    # Mercator overstates distance by 1/cos(latitude): search
                    # generously here, test geodesically below.
                    distances = distances[distances["dist"] <= 1.5 * distance_threshold]
                    print(distances)
                    if len(distances.index) > 0:
                        distances.columns = [
                            "from_node",
                            "from_geometry",
                            "node_id",
                            "dist",
                        ]
                        distances = pd.merge(distances, c2, how="left", on=["node_id"])
                        distances.rename(
                            columns={"node_id": "to_node", "geometry": "to_geometry"},
                            inplace=True,
                        )
                        distances = distances[
                            geodesic_distances(
                                gpd.GeoSeries(distances.from_geometry.values, crs=epsg_meters),
                                gpd.GeoSeries(distances.to_geometry.values, crs=epsg_meters),
                            )
                            <= distance_threshold
                        ].reset_index(drop=True)
                        if distances.empty:
                            continue
                        distances["geometry"] = distances.progress_apply(
                            lambda x: LineString([x.from_geometry, x.to_geometry]),
                            axis=1,
                        )
                        distances["edge_id"] = list(
                            max_edge_id + 1 + distances.index.values
                        )
                        distances["edge_id"] = distances.progress_apply(
                            lambda x: f"e_{x.edge_id}", axis=1
                        )
                        distances.drop(
                            ["from_geometry", "to_geometry", "dist"],
                            axis=1,
                            inplace=True,
                        )
                        distances = add_attributes(
                            distances, inputs["project_attributes"]
                        )
                        distances = gpd.GeoDataFrame(
                            distances, geometry="geometry", crs=epsg_meters
                        )
                        distances = distances.to_crs(epsg=df_crs)
                        component_dfs.append(distances)
                        max_edge_id = max(max_edge_id + 1 + distances.index.values)

            nodes = nodes.to_crs(epsg=df_crs)
            if len(component_dfs) > 0:
                edges = pd.concat([edges] + component_dfs, axis=0, ignore_index=True)
                edges = gpd.GeoDataFrame(edges, geometry="geometry", crs=df_lines.crs)
                edges["length_m"] = geodesic_lengths(edges.geometry)
                edges = edges[edges["length_m"] > 0]

            edges, nodes = components(
                edges, nodes, "node_id", "edge_id", "from_node", "to_node"
            )
            output_file_name = inputs["project_name"].lower().replace(" ", "_")
            gpd.GeoDataFrame(nodes, geometry="geometry", crs=df_lines.crs).to_file(
                os.path.join(rail_paths, f"{output_file_name}.gpkg"),
                layer="nodes",
                driver="GPKG",
            )
            gpd.GeoDataFrame(edges, geometry="geometry", crs=df_lines.crs).to_file(
                os.path.join(rail_paths, f"{output_file_name}.gpkg"),
                layer="edges",
                driver="GPKG",
            )

    # Other databases
    input_descriptions = [
        {"project_name": "Conakry-Kankan Railway", "find_nearest": False},
        {"project_name": "Simandou railway project", "find_nearest": False},
        {"project_name": "Togo Rail", "find_nearest": False},
        {"project_name": "Ghana Burkina Faso", "find_nearest": False},
        {"project_name": "Standard Gauge Railway", "find_nearest": False},
        {
            "project_name": "East Africa Railway",
            "find_nearest": True,
            "project_attributes": {
                "country": "Kenya-Uganda-DRC-Rwanda-Burundi-South Sudan-Ethopia",
                "status": "proposed",
                "mode": "mixed",
                "gauge": 1435,
                "line": "East Africa Standard Gauge Railway",
            },
            "distance_threshold": 15.0,
        },
        {
            "project_name": "Kinshasa Ilebo Railway",
            "find_nearest": True,
            "project_attributes": {
                "country": "DRC",
                "status": "proposed",
                "mode": "mixed",
                "gauge": 1435,
                "line": "Kinshasa - Ilebo Railway",
            },
            "distance_threshold": 2.0,
        },
    ]

    processinng_step_two = True
    if processinng_step_two is True:
        rail_edges = gpd.read_file(
            africa_railways,
            layer="edges",
        )
        max_edge_id = max(rail_edges.oid.values.tolist())
        rail_edges = delete_base_edges(
            rail_edges, authored.get("rail_base_edge_deletions", [])
        )
        df_crs = int(str(rail_edges.crs).split(":")[1])
        rail_nodes_path = africa_rail_nodes
        with open(rail_nodes_path, encoding="utf8") as fh:
            rail_nodes = json.load(fh)
        rail_nodes = convert_json_geopandas(rail_nodes)
        rail_nodes = rail_nodes.to_crs(epsg=4326)
        rail_nodes = restore_missing_endpoint_nodes(rail_edges, rail_nodes)
        max_node_id = max(rail_nodes.oid.values.tolist())
        base_max_node_id = max_node_id
        base_max_edge_id = max_edge_id

        select_ids = list(
            set(
                rail_edges["source"].values.tolist()
                + rail_edges["target"].values.tolist()
            )
        )
        rail_nodes = rail_nodes[rail_nodes["oid"].isin(select_ids)]

        print("* Selected main rail edges and nodes")
        all_edges = [rail_edges]
        all_nodes = [rail_nodes]
        for inputs in input_descriptions:
            output_file_name = inputs["project_name"].lower().replace(" ", "_")
            df_nodes = gpd.read_file(
                os.path.join(rail_paths, f"{output_file_name}.gpkg"), layer="nodes"
            )

            df_nodes["oid"] = list(max_node_id + 1 + df_nodes.index.values)
            for del_col in ["component"]:
                if del_col in df_nodes.columns.values.tolist():
                    df_nodes.drop(del_col, axis=1, inplace=True)

            df_edges = gpd.read_file(
                os.path.join(rail_paths, f"{output_file_name}.gpkg"), layer="edges"
            )

            for del_col in ["oid", "edge_id", "source", "target", "component"]:
                if del_col in df_edges.columns.values.tolist():
                    df_edges.drop(del_col, axis=1, inplace=True)

            df_edges = pd.merge(
                df_edges,
                df_nodes[["node_id", "oid"]],
                how="left",
                left_on=["from_node"],
                right_on=["node_id"],
            )
            df_edges.rename(columns={"oid": "source"}, inplace=True)
            df_edges.drop(["from_node", "node_id"], axis=1, inplace=True)
            df_edges = pd.merge(
                df_edges,
                df_nodes[["node_id", "oid"]],
                how="left",
                left_on=["to_node"],
                right_on=["node_id"],
            )
            df_edges.rename(columns={"oid": "target"}, inplace=True)
            df_edges.drop(["to_node", "node_id"], axis=1, inplace=True)
            df_edges["oid"] = list(max_edge_id + 1 + df_edges.index.values)

            all_edges.append(df_edges)
            max_edge_id = max(max_edge_id + 1 + df_edges.index.values)
            if inputs["find_nearest"] is True:
                distance_threshold = inputs["distance_threshold"]
                c2 = rail_nodes.copy()[["oid", "geometry"]].to_crs(epsg=epsg_meters)
                c1 = df_nodes.copy()[["oid", "geometry"]].to_crs(epsg=epsg_meters)
                c1.rename(columns={"oid": "source"}, inplace=True)
                dist = ckdnearest(c1, c2)
                dist["dist"] = geodesic_distances(
                    gpd.GeoSeries(dist.geometry.values, crs=epsg_meters),
                    gpd.GeoSeries(
                        c2.set_index("oid").geometry.loc[dist.oid].values,
                        crs=epsg_meters,
                    ),
                )
                same_points = dist[dist["dist"] <= 1.0e-2]
                if len(same_points.index) > 0:
                    for r in same_points.itertuples():
                        df_nodes.loc[df_nodes.oid == r.source, "oid"] = r.oid
                        df_edges.loc[df_edges.source == r.source, "source"] = r.oid
                        df_edges.loc[df_edges.target == r.source, "target"] = r.oid
                    df_nodes = df_nodes[
                        ~df_nodes.oid.isin(same_points.oid.values.tolist())
                    ]
                distances = dist[
                    (dist["dist"] > 1.0e-2) & (dist["dist"] <= distance_threshold)
                ]
                if len(distances.index) > 0:
                    distances.columns = ["source", "from_geometry", "oid", "dist"]
                    distances = pd.merge(distances, c2, how="left", on=["oid"])
                    distances.rename(
                        columns={"oid": "target", "geometry": "to_geometry"},
                        inplace=True,
                    )
                    distances["geometry"] = distances.progress_apply(
                        lambda x: LineString([x.from_geometry, x.to_geometry]), axis=1
                    )
                    distances["oid"] = list(max_edge_id + 1 + distances.index.values)
                    distances.drop(
                        ["from_geometry", "to_geometry", "dist"], axis=1, inplace=True
                    )
                    distances = add_attributes(distances, inputs["project_attributes"])
                    distances = gpd.GeoDataFrame(
                        distances, geometry="geometry", crs=epsg_meters
                    )
                    distances = distances.to_crs(epsg=df_crs)
                    all_edges.append(distances)
                    max_edge_id = max(max_edge_id + 1 + distances.index.values)

            all_nodes.append(df_nodes)
            max_node_id = max(max_node_id + 1 + df_nodes.index.values)
            print(f"* Added rail edges and nodes for {inputs['project_name']}")

        all_edges = pd.concat(all_edges, axis=0, ignore_index=True)
        all_nodes = pd.concat(all_nodes, axis=0, ignore_index=True)
        all_edges = gpd.GeoDataFrame(all_edges, geometry="geometry", crs=rail_edges.crs)
        all_nodes = gpd.GeoDataFrame(all_nodes, geometry="geometry", crs=rail_edges.crs)
        all_edges = set_line_status(all_edges, authored.get("rail_line_status", []))

        # Close T-junctions: project line ends that stop short of (or overshoot)
        # another line mid-span are joined to the nearest edge, not only to the
        # nearest node. Then add authored connectors for reviewed gaps.
        graph = RailGraph(all_edges, all_nodes)
        project_nodes = set(all_nodes.oid[all_nodes.oid > base_max_node_id])
        joins = join_dangling_ends(graph, project_nodes, join_threshold_m)
        joins += add_authored_connectors(graph, authored.get("rail_connectors", []))
        project_edges = set(all_edges.oid[all_edges.oid > base_max_edge_id]) | {
            oid for oid in graph.current_edges().oid if oid > base_max_edge_id
        }
        gaps, watch = connectivity_gaps(
            graph,
            project_edges,
            [
                "East Africa Standard Gauge Railway",
                "Ethio-Djibouti Railway",
                "Great Lakes Line (Kisangani – Ubundu)",
                "Tema-Ouagadougou Railway",
                "Lomé – Cinkassé Railway",
                "Conakry-Kankan Railway",
            ],
        )
        os.makedirs(os.path.dirname(gap_report) or ".", exist_ok=True)
        gaps.to_csv(gap_report, index=False)
        watch.to_csv(gap_report.replace(".csv", "-watch.csv"), index=False)
        pd.DataFrame(joins).to_csv(join_report, index=False)
        print(watch.to_string(index=False))
        all_edges = graph.current_edges()
        all_nodes = graph.current_nodes()

        edges, nodes = components(
            all_edges, all_nodes, "oid", "oid", "source", "target"
        )
        print("* Added components")

        nodes = gpd.GeoDataFrame(nodes, geometry="geometry", crs=rail_edges.crs)
        nodes = add_iso_code(nodes, "oid", africa_adm0)
        for del_col in ["node_id", "index", "index_right"]:
            if del_col in nodes.columns.values.tolist():
                nodes.drop(del_col, axis=1, inplace=True)

        nodes.rename(columns={"oid": "id", "type": "infra"}, inplace=True)

        edges = gpd.GeoDataFrame(edges, geometry="geometry", crs=rail_edges.crs)
        if "length" in edges.columns.values.tolist():
            edges.drop("length", axis=1, inplace=True)
        edges["length_m"] = geodesic_lengths(edges.geometry)

        edges = pd.merge(
            edges,
            nodes[["id", "iso3"]],
            how="left",
            left_on=["source"],
            right_on=["id"],
        )
        edges.rename(columns={"iso3": "from_iso_a3"}, inplace=True)
        edges.drop("id", axis=1, inplace=True)

        edges = pd.merge(
            edges,
            nodes[["id", "iso3"]],
            how="left",
            left_on=["target"],
            right_on=["id"],
        )
        edges.rename(columns={"iso3": "to_iso_a3"}, inplace=True)
        edges.drop("id", axis=1, inplace=True)

        nodes["id"] = nodes.progress_apply(lambda x: f"railn_{x.id}", axis=1)
        edges["oid"] = edges.progress_apply(lambda x: f"raile_{x.oid}", axis=1)
        edges["source"] = edges.progress_apply(lambda x: f"railn_{x.source}", axis=1)
        edges["target"] = edges.progress_apply(lambda x: f"railn_{x.target}", axis=1)
        edges.rename(
            columns={
                "oid": "id",
                "source": "from_id",
                "target": "to_id",
                "type": "infra",
                "from_iso_a3": "from_iso3",
                "to_iso_a3": "to_iso3",
            },
            inplace=True,
        )

        gpd.GeoDataFrame(nodes, geometry="geometry", crs=rail_edges.crs).to_file(
            output_network,
            layer="nodes",
            driver="GPKG",
        )
        gpd.GeoDataFrame(edges, geometry="geometry", crs=rail_edges.crs).to_file(
            output_network,
            layer="edges",
            driver="GPKG",
        )


if __name__ == "__main__":
    main()
