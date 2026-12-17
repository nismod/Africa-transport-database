"""Finish the core road network: published columns, components and costs.

Takes the selected network after facility access paths and corridor routes
are added. Paved status, material, lanes and asset type come from the
topology (tools/road_topology), with missing OSM surfaces filled from Planet
2024 (aftdb.surface); this step adds the Planet surface columns and terrain
metrics (aftdb.terrain), connected components, border
flags, the source citation and replacement/upgrade/maintenance costs
(aftdb.costs), and writes edges and nodes in the published schema
(aftdb.roads).
"""

import click
import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from aftdb.costs import cost_groups, load_parameters, road_costs
from aftdb.roadgraph import RoadGraph, node_refs
from aftdb.surface import read_planet
from aftdb.roads import (
    COST_COLUMNS,
    EDGE_SCHEMA,
    NODE_SCHEMA,
    add_attributes,
    tidy_edges,
    tidy_nodes,
    write_geoparquet,
)


@click.command()
@click.option("--edges", required=True, type=click.Path(exists=True))
@click.option("--nodes", required=True, type=click.Path(exists=True))
@click.option("--costs", required=True, type=click.Path(exists=True))
@click.option("--parameters", required=True, type=click.Path(exists=True))
@click.option("--planet-manifest", required=True, type=click.Path(exists=True))
@click.option("--terrain", required=True, type=click.Path(exists=True), help="Edge terrain metrics")
@click.option("--osm-snapshot", required=True)
@click.option("--output-edges", required=True, type=click.Path())
@click.option("--output-nodes", required=True, type=click.Path())
def main(edges, nodes, costs, parameters, planet_manifest, terrain, osm_snapshot,
         output_edges, output_nodes):
    edges = gpd.read_parquet(edges)
    nodes = gpd.read_parquet(nodes)
    if edges.id.duplicated().any() or nodes.id.duplicated().any():
        raise click.ClickException("Duplicate road edge or node IDs")
    missing = (set(edges.from_id) | set(edges.to_id)) - set(nodes.id)
    if missing:
        raise click.ClickException(f"{len(missing)} edge endpoints are not in the nodes")
    nodes = nodes[nodes.id.isin(set(edges.from_id) | set(edges.to_id))]

    # Connected components (labels by vertex; isolated self-loops get their own).
    from_ref, to_ref = node_refs(edges.from_id.to_numpy()), node_refs(edges.to_id.to_numpy())
    graph = RoadGraph(from_ref, to_ref, edges.length_m.to_numpy(), np.arange(len(edges)))
    labels = graph.components()
    nodes = nodes.assign(component=labels[graph.codes(node_refs(nodes.id.to_numpy()))])
    edges = edges.assign(component=labels[graph.codes(from_ref)])
    print(f"{len(np.unique(labels)):,} connected components", flush=True)

    terrain = pq.read_table(terrain)
    terrain = terrain.filter(pc.is_in(terrain["id"], value_set=pa.array(edges.id.to_numpy(), pa.string())))
    edges = add_attributes(edges, read_planet(planet_manifest), terrain.to_pandas())
    print(edges.groupby(["tag_highway", "surface_source"]).length_m.sum().div(1000).round(0)
          .unstack().to_string(), flush=True)
    edges = tidy_edges(edges, osm_snapshot)
    priced = road_costs(
        cost_groups(edges), pd.read_excel(costs, sheet_name=None), load_parameters(parameters)
    )
    for column in COST_COLUMNS:
        edges[column] = priced[column].round(0).to_numpy()
    edges = edges.sort_values("id").reset_index(drop=True)
    nodes = tidy_nodes(nodes, osm_snapshot).sort_values("id").reset_index(drop=True)
    write_geoparquet(edges, output_edges, EDGE_SCHEMA)
    write_geoparquet(nodes, output_nodes, NODE_SCHEMA)
    print(
        f"Core network: {len(edges):,} edges ({edges.length_m.sum() / 1000:,.0f} km), "
        f"{len(nodes):,} nodes"
    )
    print(edges.groupby("tag_highway").length_m.sum().div(1000).round(0).to_string())


if __name__ == "__main__":
    main()
