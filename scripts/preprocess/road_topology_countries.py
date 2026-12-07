"""Add country codes to the road topology and sort it by country.

tools/road_topology writes edges and nodes without country codes. Each node
takes the ISO3 code of the boundary polygon containing it, else of the
geodesically nearest one (aftdb.boundaries.assign_iso3); each edge takes the
codes of its end nodes. Edges are sorted by (from_iso_a3, to_iso_a3) and nodes
by iso_a3, in row groups of about a million rows, so readers can select
countries with Parquet filters.
"""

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


@click.command()
@click.option("--edges", required=True, type=click.Path(exists=True))
@click.option("--nodes", required=True, type=click.Path(exists=True))
@click.option("--countries", required=True, type=click.Path(exists=True))
@click.option("--output-edges", required=True, type=click.Path())
@click.option("--output-nodes", required=True, type=click.Path())
def main(edges, nodes, countries, output_edges, output_nodes):
    node_table = pq.read_table(nodes)
    points = gpd.GeoSeries(shapely.from_wkb(node_table["geometry"].to_numpy()), crs=4326)
    codes = assign_iso3(points, BoundaryIndex(read_boundaries(countries)))
    del points
    node_table = replace(node_table, "iso_a3", pa.array(codes.iso3.to_numpy(), pa.string()))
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
