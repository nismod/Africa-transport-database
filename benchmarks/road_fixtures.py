"""Fixture construction and independent correctness oracles, not topology kernels."""

import collections
import json


def imports():
    import geopandas as gpd
    import networkx as nx
    import numpy as np
    import pandas as pd
    import shapely
    import snkit.network as sn

    return gpd, nx, np, pd, shapely, sn


def grid(side):
    gpd, _, _, _, shapely, sn = imports()
    xy = {
        j * side + i: (i * 100.0, j * 100.0) for j in range(side) for i in range(side)
    }
    ways = []
    for j in range(side):
        refs = []
        for i in range(side):
            refs.append(j * side + i)
            if i < side - 1:
                shape = side * side + j * (side - 1) + i
                xy[shape] = (i * 100.0 + 50, j * 100.0 + 5)
                refs.append(shape)
        ways.append(refs)
    ways.extend([[j * side + i for j in range(side)] for i in range(side)])
    nodes = gpd.GeoDataFrame(
        {"ref": list(range(side * side)), "id": [f"n{i}" for i in range(side * side)]},
        geometry=[shapely.Point(xy[i]) for i in range(side * side)],
        crs=3395,
    )
    raw = gpd.GeoDataFrame(
        {"way_id": list(range(len(ways)))},
        geometry=[shapely.LineString([xy[ref] for ref in refs]) for refs in ways],
        crs=3395,
    )
    # Analytic expected segments for this grid only: this is an oracle,
    # not an implementation of general line splitting or topology inference.
    rows = []
    for way_id in range(2 * side):
        for position in range(side - 1):
            if way_id < side:
                a = way_id * side + position
                b = a + 1
                shape = side * side + way_id * (side - 1) + position
                geometry = shapely.LineString([xy[a], xy[shape], xy[b]])
            else:
                a = position * side + way_id - side
                b = a + side
                geometry = shapely.LineString([xy[a], xy[b]])
            rows.append(
                {
                    "id": f"e{len(rows)}",
                    "way_id": way_id,
                    "from_ref": a,
                    "to_ref": b,
                    "from_id": f"n{a}",
                    "to_id": f"n{b}",
                    "geometry": geometry,
                }
            )
    network = sn.Network(
        nodes=nodes, edges=gpd.GeoDataFrame(rows, geometry="geometry", crs=3395)
    )
    return network, sn.Network(nodes=nodes, edges=raw), ways, xy


def fragmented(count, chain=10):
    gpd, _, _, _, shapely, sn = imports()
    nodes, edges = [], []
    for c in range(count):
        for i in range(chain + 1):
            nodes.append(
                {
                    "id": f"n{c}_{i}",
                    "truth": c,
                    "geometry": shapely.Point(i * 100, c * 100),
                }
            )
        for i in range(chain):
            edges.append(
                {
                    "id": f"e{c}_{i}",
                    "from_id": f"n{c}_{i}",
                    "to_id": f"n{c}_{i + 1}",
                    "geometry": shapely.LineString(
                        [(i * 100, c * 100), ((i + 1) * 100, c * 100)]
                    ),
                }
            )
        # One parallel edge per component checks attribute/row retention.
        edges.append({**edges[-1], "id": f"parallel{c}"})
    for i in range(max(1, count // 10)):
        nodes.append(
            {
                "id": f"isolated{i}",
                "truth": count + i,
                "geometry": shapely.Point(-100, i * 100),
            }
        )
    return sn.Network(
        nodes=gpd.GeoDataFrame(nodes, crs=3395), edges=gpd.GeoDataFrame(edges, crs=3395)
    )


def parquet_prefix(path, limit):
    gpd, _, _, _, shapely, sn = imports()
    import pyarrow as pa
    import pyarrow.parquet as pq

    source = pq.ParquetFile(path)
    schema = source.schema_arrow
    geo = json.loads(schema.metadata[b"geo"])
    geom = geo["primary_column"]
    chunks, remaining = [], limit
    for batch in source.iter_batches(
        batch_size=min(limit, 100000), columns=["id", "from_id", "to_id", geom]
    ):
        selected = batch.slice(0, remaining)
        chunks.append(selected)
        remaining -= len(selected)
        if not remaining:
            break
    table = pa.Table.from_batches(chunks)
    edges = table.drop([geom]).to_pandas()
    edges["geometry"] = shapely.from_wkb(table[geom].to_numpy())
    crs = geo["columns"][geom]["crs"]
    edges = gpd.GeoDataFrame(edges, crs=crs)
    node_xy = {}
    for endpoint, index in (("from_id", 0), ("to_id", -1)):
        for node_id, point in zip(
            edges[endpoint], shapely.get_point(edges.geometry.array, index)
        ):
            if node_id in node_xy and node_xy[node_id].distance(point) > 1e-8:
                raise ValueError(f"Inconsistent endpoint geometry for {node_id}")
            node_xy[node_id] = point
    nodes = gpd.GeoDataFrame(
        {"id": list(node_xy)}, geometry=list(node_xy.values()), crs=crs
    )
    nodes["ref"] = nodes.id
    edges["from_ref"], edges["to_ref"] = edges.from_id, edges.to_id
    return sn.Network(nodes=nodes, edges=edges)


def geometry_signature(edges):
    _, _, _, _, shapely, _ = imports()
    keys = shapely.to_wkb(
        shapely.normalize(shapely.set_precision(edges.geometry.array, 1e-6)), hex=True
    )
    return collections.Counter(zip(edges.way_id, keys))


def validate(output, input_network, operation, expected=None):
    _, nx, _, pd, _, _ = imports()
    assert len(output.nodes) == len(input_network.nodes), "Node rows changed"
    if operation in ("snkit_topology",):
        assert output.edges.from_id.tolist() == input_network.edges.from_id.tolist(), (
            "from_id differs"
        )
        assert output.edges.to_id.tolist() == input_network.edges.to_id.tolist(), (
            "to_id differs"
        )
    elif operation in ("snkit_split",):
        assert geometry_signature(output.edges) == geometry_signature(expected.edges), (
            "Split geometries or way ancestry differ"
        )
    else:
        truth = input_network.nodes.get("truth")
        if truth is None:
            # Independent of component label numbering, use the alternative
            # graph traversal as an oracle for a real-data prefix.
            graph = nx.Graph()
            graph.add_nodes_from(input_network.nodes.id)
            graph.add_edges_from(
                input_network.edges[["from_id", "to_id"]].itertuples(
                    index=False, name=None
                )
            )
            parts = {
                node: i
                for i, group in enumerate(nx.connected_components(graph))
                for node in group
            }
            truth = input_network.nodes.id.map(parts)
        labels = output.nodes.component_id
        groups = pd.DataFrame({"truth": truth.to_numpy(), "label": labels.to_numpy()})
        assert groups.groupby("truth").label.nunique().max() == 1, "Component split"
        assert groups.groupby("label").truth.nunique().max() == 1, "Components merged"
        lookup = output.nodes.set_index("id").component_id
        assert output.edges.component_id.eq(output.edges.from_id.map(lookup)).all(), (
            "Edge label differs from node"
        )
        assert output.edges.component_id.eq(output.edges.to_id.map(lookup)).all(), (
            "Edge crosses component labels"
        )
        assert len(output.edges) == len(input_network.edges), "Parallel edges lost"
