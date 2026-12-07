"""Helper functions for building and analysing the transport networks"""


import geopandas as gpd
import igraph as ig
import numpy as np
import pandas as pd
import snkit
import snkit.network
from scipy.spatial import cKDTree
from shapely.geometry import LineString, shape
from tqdm import tqdm

from aftdb.geo import geodesic_distances

tqdm.pandas()

def create_edges_from_nearest_node_joins(
    from_df,
    to_df,
    from_id_column,
    to_id_column,
    from_iso_column,
    to_iso_column,
    from_mode,
    to_mode,
    # connection_type,
    distance_threshold=2000,
):
    from_df.rename(
        columns={from_id_column: "from_id", from_iso_column: "from_iso_a3"},
        inplace=True,
    )
    to_df.rename(
        columns={to_id_column: "to_id", to_iso_column: "to_iso_a3"}, inplace=True
    )
    from_df["from_infra"] = from_mode
    to_df["to_infra"] = to_mode

    from_to_df = ckdnearest(
        from_df[["from_id", "from_iso_a3", "from_infra", "geometry"]],
        to_df[["to_id", "to_iso_a3", "to_infra", "geometry"]],
    )
    from_to_df["link_type"] = f"{from_mode}-{to_mode}"
    # from_to_df["connection_type"] = connection_type

    # The nearest node is found in the frames' (projected) CRS; the distance
    # and the threshold test are geodesic.
    if len(from_to_df):
        targets = to_df.set_index("to_id").geometry
        from_to_df["dist"] = geodesic_distances(
            gpd.GeoSeries(from_to_df.geometry.values, crs=from_df.crs),
            gpd.GeoSeries(targets.loc[from_to_df.to_id].values, crs=to_df.crs),
        )
    from_to_df = from_to_df[from_to_df["dist"] <= distance_threshold]

    if len(from_to_df.index) > 0:
        from_to_df.rename(
            columns={"geometry": "from_geometry", "dist": "length_m"}, inplace=True
        )
        to_df.rename(columns={"geometry": "to_geometry"}, inplace=True)
        from_to_df = pd.merge(
            from_to_df, to_df[["to_id", "to_geometry"]], how="left", on=["to_id"]
        )
        from_to_df["geometry"] = from_to_df.progress_apply(
            lambda x: LineString([x.from_geometry, x.to_geometry]), axis=1
        )
        from_to_df.drop(["from_geometry", "to_geometry"], axis=1, inplace=True)

    return from_to_df


def convert_json_geopandas(df, epsg=4326):
    layer_dict = []
    for key, value in df.items():
        if key == "features":
            for feature in value:
                if any(feature["geometry"]["coordinates"]):
                    d1 = {"geometry": shape(feature["geometry"])}
                    d1.update(feature["properties"])
                    layer_dict.append(d1)

    return gpd.GeoDataFrame(
        pd.DataFrame(layer_dict), geometry="geometry", crs=f"EPSG:{epsg}"
    )


def components(
    edges,
    nodes,
    node_id_column="id",
    edge_id_column="id",
    from_node_column="from_id",
    to_node_column="to_id",
):
    # Adapt published string/custom-column IDs to the new unsigned-ID API.
    # Only the label columns are copied back: coordinates, attributes and
    # published IDs are not rewritten by this representation adapter.
    index = pd.Index(nodes[node_id_column])
    if not index.is_unique:
        raise ValueError("Component labelling requires unique node IDs")
    source = index.get_indexer(edges[from_node_column])
    target = index.get_indexer(edges[to_node_column])
    if (source < 0).any() or (target < 0).any():
        raise ValueError("Component labelling found unresolved endpoint IDs")
    network = snkit.Network(
        nodes=gpd.GeoDataFrame(
            {"id": np.arange(len(nodes), dtype="uint64")},
            geometry=nodes.geometry.reset_index(drop=True),
            crs=nodes.crs,
        ),
        edges=gpd.GeoDataFrame(
            {
                "id": np.arange(len(edges), dtype="uint64"),
                "from_id": source.astype("uint64"),
                "to_id": target.astype("uint64"),
            },
            geometry=edges.geometry.reset_index(drop=True),
            crs=edges.crs,
        ),
    )
    # We only need labels, so keep the library result in its array layout
    # rather than allocating another full set of Shapely geometries.
    labelled = snkit.label_components(snkit.to_arrays(network))
    edges["component"] = labelled.edges.component.to_numpy()
    nodes["component"] = labelled.nodes.component.to_numpy()
    print(f"Assigned {labelled.nodes.component.nunique()} connected components")

    return edges, nodes


def add_lines(x, from_nodes_df, to_nodes_df, from_nodes_id, to_nodes_id):
    from_point = from_nodes_df[from_nodes_df[from_nodes_id] == x[from_nodes_id]]
    to_point = to_nodes_df[to_nodes_df[to_nodes_id] == x[to_nodes_id]]
    return LineString([from_point.geometry.values[0], to_point.geometry.values[0]])


def ckdnearest(gdA, gdB):
    """Taken from https://gis.stackexchange.com/questions/222315/finding-nearest-point-in-other-geodataframe-using-geopandas"""
    nA = np.array(list(gdA.geometry.apply(lambda x: (x.x, x.y))))
    nB = np.array(list(gdB.geometry.apply(lambda x: (x.x, x.y))))
    btree = cKDTree(nB)
    dist, idx = btree.query(nA, k=1)
    gdB_nearest = gdB.iloc[idx].drop(columns="geometry").reset_index(drop=True)
    gdf = pd.concat(
        [gdA.reset_index(drop=True), gdB_nearest, pd.Series(dist, name="dist")], axis=1
    )

    return gdf


def create_network_from_nodes_and_edges(
    nodes,
    edges,
    node_edge_prefix,
    snap_distance=None,
    geometry_precision=False,
    by=None,
    drop_duplicate_nodes=False,
    check_linestrings=True,
):
    """Build a topological network from node and edge geodataframes

    Parameters
    ----------
    nodes, edges : geopandas.GeoDataFrame
        Nodes may be None, in which case endpoints are derived from the edges.
    node_edge_prefix : str
        Prefix for the generated node and edge ids.
    snap_distance : float, optional
        If given, link nodes to their nearest edge rather than snapping them.
    geometry_precision : bool, default False
        Round geometries to 5 decimal places.
    by : list, optional
        Columns to merge edges on.
    drop_duplicate_nodes : bool, default False
        Drop nodes sharing a geometry after adding endpoints.
    check_linestrings : bool, default True
        Assert that every edge is a LineString once edges have been split.

    Notes
    -----
    ``drop_duplicate_nodes`` and ``check_linestrings`` exist because the two
    copies of this function that used to live in the scripts differed in these
    two steps only. The defaults keep each caller's behaviour unchanged; the
    two should be reconciled once a full run confirms which is wanted.
    """
    edges.columns = map(str.lower, edges.columns)
    if "id" in edges.columns.values.tolist():
        edges.rename(columns={"id": "e_id"}, inplace=True)

    # Deal with empty edges (drop)
    empty_idx = edges.geometry.apply(lambda e: e is None or e.is_empty)
    if empty_idx.sum():
        empty_edges = edges[empty_idx]
        print(f"Found {len(empty_edges)} empty edges.")
        print(empty_edges)
        edges = edges[~empty_idx].copy()

    network = snkit.network.Network(nodes, edges)
    print("* Done with network creation")

    network = snkit.network.split_multilinestrings(network)
    print("* Done with splitting multilines")
    if geometry_precision is True:
        network = snkit.network.round_geometries(network, precision=5)
        print("* Done with rounding off geometries")

    if nodes is not None:
        if snap_distance is not None:
            # network = snkit.network.link_nodes_to_edges_within(network, snap_distance, tolerance=1e-10)
            network = snkit.network.link_nodes_to_nearest_edge(network)
            print("* Done with joining nodes to edges")
        else:
            network = snkit.network.snap_nodes(network)
            print("* Done with snapping nodes to edges")
        # network.nodes = snkit.network.drop_duplicate_geometries(network.nodes)
        # print ('* Done with dropping same geometries')

        # network = snkit.network.split_edges_at_nodes(network,tolerance=9e-10)
        # print ('* Done with splitting edges at nodes')

    network = snkit.network.add_endpoints(network)
    print("* Done with adding endpoints")

    if drop_duplicate_nodes:
        network.nodes = snkit.network.drop_duplicate_geometries(network.nodes)
        print("* Done with dropping same geometries")

    network = snkit.network.split_edges_at_nodes(network, tolerance=1e-9)
    print("* Done with splitting edges at nodes")

    if check_linestrings:
        assert set(network.edges.geometry.type.values) == {"LineString"}

    network = snkit.network.add_ids(
        network, edge_prefix=f"{node_edge_prefix}e", node_prefix=f"{node_edge_prefix}n"
    )
    network = snkit.network.add_topology(network, id_col="id")
    print("* Done with network topology")

    if by is not None:
        network = snkit.network.merge_edges(network, by=by)
        print("* Done with merging network")

    network.edges.rename(
        columns={"from_id": "from_node", "to_id": "to_node", "id": "edge_id"},
        inplace=True,
    )
    network.nodes.rename(columns={"id": "node_id"}, inplace=True)

    return network


def network_od_path_estimations(graph, source, target, cost_criteria, path_id_column):
    """Estimate the paths, distances, times, and costs for given OD pair

    Parameters
    ---------
    graph
        igraph network structure
    source
        String/Float/Integer name of Origin node ID
    source
        String/Float/Integer name of Destination node ID
    tonnage : float
        value of tonnage
    vehicle_weight : float
        unit weight of vehicle
    cost_criteria : str
        name of generalised cost criteria to be used: min_gcost or max_gcost
    time_criteria : str
        name of time criteria to be used: min_time or max_time
    fixed_cost : bool

    Returns
    -------
    edge_path_list : list[list]
        nested lists of Strings/Floats/Integers of edge ID's in routes
    path_dist_list : list[float]
        estimated distances of routes
    path_time_list : list[float]
        estimated times of routes
    path_gcost_list : list[float]
        estimated generalised costs of routes

    """
    paths = graph.get_shortest_paths(
        source, target, weights=cost_criteria, output="epath"
    )

    edge_path_list = []
    path_gcost_list = []
    # for p in range(len(paths)):
    for path in paths:
        edge_path = []
        path_gcost = 0
        if path:
            for n in path:
                edge_path.append(graph.es[n][path_id_column])
                path_gcost += graph.es[n][cost_criteria]

        edge_path_list.append(edge_path)
        path_gcost_list.append(path_gcost)

    return edge_path_list, path_gcost_list


def create_igraph_from_dataframe(graph_dataframe, directed=False, simple=False):
    graph = ig.Graph.TupleList(
        graph_dataframe.itertuples(index=False),
        edge_attrs=list(graph_dataframe.columns)[2:],
        directed=directed,
    )
    if simple:
        graph.simplify()

    es, vs, simple = graph.es, graph.vs, graph.is_simple()
    d = "directed" if directed else "undirected"
    s = "simple" if simple else "multi"
    print(
        "Created {}, {} {}: {} edges, {} nodes.".format(
            s, d, "igraph", len(es), len(vs)
        )
    )

    return graph
