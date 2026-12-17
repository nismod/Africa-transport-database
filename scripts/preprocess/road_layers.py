"""Write the core and minor road layers and the core GeoPackage.

core: the finished core network (road_core.py).
minor: every other edge of the full road topology, and every topology node
    not in core, in the same schema with network columns and costs null.

Together they are the whole topology: loading core alone gives the main
network; appending minor gives the full routable network with no further
joins. Output:

- ``<edges-dataset>/layer=core/part-0.parquet``, ``layer=minor/part-<n>.parquet``
  (and the same for nodes): GeoParquet, Hive-partitioned on ``layer``;
- the core network as the GeoPackage published in v3 (layers nodes, edges);
- a JSON report of layer sizes and the checks below, which fail the step:
  core and minor share no edge or node; core + minor edges and nodes are the
  whole topology; every edge endpoint is a core or minor node, and every
  core edge endpoint a core node.
"""

import json
import shutil
from pathlib import Path

import click
import geopandas as gpd
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from aftdb.roadgraph import to_geodataframe
from aftdb.roads import (
    EDGE_SCHEMA,
    NODE_SCHEMA,
    add_attributes,
    tidy_edges,
    tidy_nodes,
    to_table,
)
from aftdb.surface import read_planet


def reset(directory):
    directory = Path(directory)
    if directory.exists():
        shutil.rmtree(directory)
    for layer in ("core", "minor"):
        (directory / f"layer={layer}").mkdir(parents=True)
    return directory


def write_minor(topology, core_ids, directory, schema, tidy, osm_snapshot, enrich=None):
    """Topology rows not in ``core_ids``, one part per row group; their count,
    length (edges only) and every from/to node ID they use. ``enrich(frame,
    group)`` adds attributes to a row group's rows before tidying."""
    source = pq.ParquetFile(topology)
    count, length, ends = 0, 0.0, []
    for group in range(source.num_row_groups):
        table = source.read_row_group(group)
        table = table.filter(pc.invert(pc.is_in(table["id"], value_set=core_ids)))
        if len(table) == 0:
            continue
        frame = to_geodataframe(table, topology)
        if enrich is not None:
            frame = enrich(frame, group)
        frame = tidy(frame, osm_snapshot)
        pq.write_table(
            to_table(frame, schema),
            Path(directory) / "layer=minor" / f"part-{group:04d}.parquet",
            compression="zstd",
        )
        count += len(frame)
        if "length_m" in frame:
            length += frame.length_m.sum()
            ends.append(pc.unique(pa.concat_arrays([table["from_id"].combine_chunks(),
                                                    table["to_id"].combine_chunks()])))
    return count, length, ends


@click.command()
@click.option("--core-edges", required=True, type=click.Path(exists=True))
@click.option("--core-nodes", required=True, type=click.Path(exists=True))
@click.option("--topology-edges", required=True, type=click.Path(exists=True))
@click.option("--topology-nodes", required=True, type=click.Path(exists=True))
@click.option("--planet-manifest", required=True, type=click.Path(exists=True))
@click.option("--terrain", required=True, type=click.Path(exists=True),
              help="Edge terrain metrics, in topology row order")
@click.option("--osm-snapshot", required=True)
@click.option("--output-edges-dataset", required=True, type=click.Path())
@click.option("--output-nodes-dataset", required=True, type=click.Path())
@click.option("--output-network", required=True, type=click.Path())
@click.option("--output-report", required=True, type=click.Path())
def main(core_edges, core_nodes, topology_edges, topology_nodes, planet_manifest, terrain,
         osm_snapshot, output_edges_dataset, output_nodes_dataset, output_network,
         output_report):
    errors = []
    edges_dir, nodes_dir = reset(output_edges_dataset), reset(output_nodes_dataset)
    core_edge_table = pq.read_table(core_edges)
    core_node_table = pq.read_table(core_nodes)
    pq.write_table(core_edge_table.cast(EDGE_SCHEMA), edges_dir / "layer=core" / "part-0.parquet",
                   compression="zstd")
    pq.write_table(core_node_table.cast(NODE_SCHEMA), nodes_dir / "layer=core" / "part-0.parquet",
                   compression="zstd")
    core_edge_ids = core_edge_table["id"].combine_chunks()
    core_node_ids = core_node_table["id"].combine_chunks()

    planet = read_planet(planet_manifest)
    terrain_file = pq.ParquetFile(terrain)
    if terrain_file.metadata.num_rows != pq.ParquetFile(topology_edges).metadata.num_rows:
        raise click.ClickException("The terrain table does not match the topology edges")

    def enrich(frame, group):
        # The terrain table has the topology's row groups, in the same order.
        return add_attributes(frame, planet, terrain_file.read_row_group(group).to_pandas())

    minor_edges, minor_km, ends = write_minor(
        topology_edges, core_edge_ids, edges_dir, EDGE_SCHEMA, tidy_edges, osm_snapshot, enrich
    )
    minor_km /= 1000
    print(f"Minor edges: {minor_edges:,} ({minor_km:,.0f} km)", flush=True)
    minor_nodes, _, _ = write_minor(
        topology_nodes, core_node_ids, nodes_dir, NODE_SCHEMA, tidy_nodes, osm_snapshot
    )
    print(f"Minor nodes: {minor_nodes:,}", flush=True)

    # Checks.
    topology_edge_count = pq.ParquetFile(topology_edges).metadata.num_rows
    topology_node_ids = pq.read_table(topology_nodes, columns=["id"])["id"].combine_chunks()
    core_in_topology = pc.sum(pc.is_in(core_edge_ids, value_set=pq.read_table(
        topology_edges, columns=["id"])["id"].combine_chunks())).as_py()
    if core_in_topology != len(core_edge_ids):
        errors.append(f"{len(core_edge_ids) - core_in_topology} core edges are not in the topology")
    if len(core_edge_ids) + minor_edges != topology_edge_count:
        errors.append("core + minor edges are not the whole topology (overlap or gap)")
    if len(core_node_ids) + minor_nodes != len(topology_node_ids):
        errors.append("core + minor nodes are not the whole topology (overlap or gap)")
    if pc.count_distinct(core_edge_ids).as_py() != len(core_edge_ids):
        errors.append("duplicate core edge IDs")
    core_ends = pa.concat_arrays([core_edge_table["from_id"].combine_chunks(),
                                  core_edge_table["to_id"].combine_chunks()])
    unresolved_core = pc.sum(pc.invert(pc.is_in(core_ends, value_set=core_node_ids))).as_py()
    if unresolved_core:
        errors.append(f"{unresolved_core} core edge endpoints are not core nodes")
    minor_ends = pc.unique(pa.concat_arrays(ends)) if ends else pa.array([], pa.string())
    unresolved = pc.sum(pc.invert(pc.is_in(minor_ends, value_set=topology_node_ids))).as_py()
    if unresolved:
        errors.append(f"{unresolved} minor edge endpoints are not core or minor nodes")

    # The core network as the v3 GeoPackage.
    core = to_geodataframe(core_edge_table, core_edges)
    gpd.GeoDataFrame(to_geodataframe(core_node_table, core_nodes)).to_file(
        output_network, layer="nodes", driver="GPKG"
    )
    core.to_file(output_network, layer="edges", driver="GPKG")

    core_km = float(np.sum(core_edge_table["length_m"].to_numpy())) / 1000
    report = {
        "core": {"edges": len(core_edge_ids), "nodes": len(core_node_ids), "km": round(core_km)},
        "minor": {"edges": minor_edges, "nodes": minor_nodes, "km": round(minor_km)},
        "topology": {"edges": topology_edge_count, "nodes": len(topology_node_ids)},
        "core_km_by_class": core.groupby("tag_highway").length_m.sum().div(1000).round(0).to_dict(),
        "errors": errors,
    }
    Path(output_report).write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    if errors:
        raise click.ClickException("; ".join(errors))


if __name__ == "__main__":
    main()
