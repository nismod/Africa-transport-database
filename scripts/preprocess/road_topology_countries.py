"""Add country codes to the road topology and sort it by country.

tools/road_topology writes edges and nodes without country codes. Each node
takes the ISO3 code of the boundary polygon containing it, else of the
geodesically nearest one (aftdb.boundaries.assign_iso3); each edge takes the
codes of its end nodes. Edges are sorted by (from_iso_a3, to_iso_a3) and nodes
by iso_a3, in row groups of about a million rows, so readers can select
countries with Parquet filters.

Scope parts that take their own code (Réunion, Mayotte) are relabelled after
the boundary lookup: a node coded with the part's source country (FRA) that
lies inside the part's bbox takes the part's code. Coastal nodes outside the
USGS Réunion polygon would otherwise fall to Natural Earth's France.
"""

import json

import click
import geopandas as gpd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import shapely

from aftdb.boundaries import BoundaryIndex, assign_iso3, read_boundaries

ROW_GROUP = 1_000_000


def replace(table, name, values):
    return table.set_column(table.schema.get_field_index(name), table.schema.field(name), values)


def relabel_scope_parts(points, iso3, scope_path):
    """Give nodes in a scope part's bbox, coded as its source country, the part's code."""
    iso3 = iso3.copy()
    x, y = shapely.get_x(points), shapely.get_y(points)
    with open(scope_path, encoding="utf8") as fh:
        parts = json.load(fh)["include_parts"]
    for part in parts:
        if part["iso3"] == part["source_iso3"]:
            continue
        x0, y0, x1, y1 = part["bbox"]
        inside = (iso3 == part["source_iso3"]) & (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
        if inside.any():
            print(f"Relabelled {int(inside.sum()):,} {part['source_iso3']} nodes in "
                  f"{part['name']} as {part['iso3']}", flush=True)
        iso3[inside] = part["iso3"]
    return iso3


@click.command()
@click.option("--edges", required=True, type=click.Path(exists=True))
@click.option("--nodes", required=True, type=click.Path(exists=True))
@click.option("--countries", required=True, type=click.Path(exists=True))
@click.option("--scope", "scope_path", required=True, type=click.Path(exists=True))
@click.option("--output-edges", required=True, type=click.Path())
@click.option("--output-nodes", required=True, type=click.Path())
def main(edges, nodes, countries, scope_path, output_edges, output_nodes):
    node_table = pq.read_table(nodes)
    points = shapely.from_wkb(node_table["geometry"].to_numpy())
    codes = assign_iso3(gpd.GeoSeries(points, crs=4326), BoundaryIndex(read_boundaries(countries)))
    iso3 = relabel_scope_parts(points, codes.iso3.to_numpy(dtype=object), scope_path)
    del points
    node_table = replace(node_table, "iso_a3", pa.array(iso3, pa.string()))
    node_table = node_table.sort_by([("iso_a3", "ascending"), ("id", "ascending")])
    pq.write_table(node_table, output_nodes, row_group_size=ROW_GROUP, compression="zstd")
    print(f"Wrote {len(node_table):,} nodes", flush=True)

    ids, iso = node_table["id"].combine_chunks(), node_table["iso_a3"].combine_chunks()
    del node_table
    edge_table = pq.read_table(edges)
    for end in ("from", "to"):
        position = pc.index_in(edge_table[f"{end}_id"], value_set=ids)
        if position.null_count:
            raise click.ClickException(f"{position.null_count} edge {end} nodes are not in the nodes table")
        edge_table = replace(edge_table, f"{end}_iso_a3", iso.take(position))
    order = pc.sort_indices(
        edge_table.select(["from_iso_a3", "to_iso_a3", "osm_way_id", "segment_id"]),
        sort_keys=[("from_iso_a3", "ascending"), ("to_iso_a3", "ascending"),
                   ("osm_way_id", "ascending"), ("segment_id", "ascending")],
    )
    # Over 2 GiB of WKB: gather through large_binary, write back as binary.
    schema = edge_table.schema
    geometry = schema.get_field_index("geometry")
    edge_table = edge_table.set_column(
        geometry, "geometry", edge_table["geometry"].cast(pa.large_binary())
    )
    with pq.ParquetWriter(output_edges, schema, compression="zstd") as writer:
        for start in range(0, len(order), ROW_GROUP):
            part = edge_table.take(order[start:start + ROW_GROUP])
            part = part.set_column(geometry, schema.field("geometry"), part["geometry"].cast(pa.binary()))
            writer.write_table(part.replace_schema_metadata(schema.metadata), row_group_size=ROW_GROUP)
    print(f"Wrote {len(order):,} edges", flush=True)


if __name__ == "__main__":
    main()
