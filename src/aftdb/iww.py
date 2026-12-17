"""Common network construction for the river and port preparation stages."""

import geopandas as gpd

from aftdb.utils import components, create_network_from_nodes_and_edges


def get_components_and_size(
    edges,
    nodes,
    node_id_column="node_id",
    edge_id_column="edge_id",
    from_node_column="from_node",
    to_node_column="to_node",
    network_crs=4326,
):
    edges, nodes = components(
        edges,
        nodes,
        node_id_column=node_id_column,
        edge_id_column=edge_id_column,
        from_node_column=from_node_column,
        to_node_column=to_node_column,
    )
    edges["component_size"] = edges.groupby(["component"])["component"].transform(
        "count"
    )
    nodes["component_size"] = nodes.groupby(["component"])["component"].transform(
        "count"
    )

    edges = gpd.GeoDataFrame(edges, geometry="geometry", crs=f"EPSG:{network_crs}")
    nodes = gpd.GeoDataFrame(nodes, geometry="geometry", crs=f"EPSG:{network_crs}")

    return edges, nodes


def network_creation(
    nodes_df,
    edges_df,
    edges_path,
    nodes_path,
    mode="iww",
    snap_distance=None,
    network_crs=4326,
    node_id_column="node_id",
    edge_id_column="edge_id",
    from_node_column="from_node",
    to_node_column="to_node",
):
    network = create_network_from_nodes_and_edges(
        nodes_df, edges_df, mode, snap_distance=snap_distance
    )
    edges, nodes = get_components_and_size(
        network.edges,
        network.nodes,
        node_id_column=node_id_column,
        edge_id_column=edge_id_column,
        from_node_column=from_node_column,
        to_node_column=to_node_column,
        network_crs=network_crs,
    )

    if network_crs != 4326:
        edges = edges.to_crs(epsg=4326)
        nodes = nodes.to_crs(epsg=4326)

    edges.to_parquet(edges_path)
    nodes.to_parquet(nodes_path)

    return edges, nodes
