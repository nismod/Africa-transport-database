"""Partition the road network for country-by-country connectivity processing."""

from pathlib import Path

import click
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from shapely import from_wkb, get_point, to_wkb


@click.command()
@click.option("--edges", required=True, type=click.Path(exists=True))
@click.option("--nodes", required=True, type=click.Path(exists=True))
@click.option("--output-directory", required=True, type=click.Path())
def main(edges, nodes, output_directory):
    """Cache each country's incident edges and their endpoint nodes.

    Border edges occur in both endpoint countries' caches, matching the
    original connectivity algorithm's country selection.
    """
    root = Path(output_directory)
    root.mkdir(parents=True, exist_ok=True)
    edge_file, node_file = pq.ParquetFile(edges), pq.ParquetFile(nodes)
    node_schema = node_file.schema_arrow
    edge_writers, node_writers, seen_nodes = {}, {}, {}
    count = 0
    try:
        for batch in edge_file.iter_batches(batch_size=100_000):
            table = pa.Table.from_batches([batch], schema=edge_file.schema_arrow)
            countries = set(table["from_iso_a3"].to_pylist()) | set(
                table["to_iso_a3"].to_pylist()
            )
            for country in sorted(countries - {None}):
                selected = table.filter(
                    pc.or_(
                        pc.equal(table["from_iso_a3"], country),
                        pc.equal(table["to_iso_a3"], country),
                    )
                )
                if country not in edge_writers:
                    folder = root / country
                    folder.mkdir(exist_ok=True)
                    edge_writers[country] = pq.ParquetWriter(
                        folder / "edges.parquet",
                        edge_file.schema_arrow,
                        compression="zstd",
                    )
                    node_writers[country] = pq.ParquetWriter(
                        folder / "nodes.parquet", node_schema, compression="zstd"
                    )
                    seen_nodes[country] = set()
                edge_writers[country].write_table(selected)
                geometry = from_wkb(selected["geometry"].to_pylist())
                records = []
                for endpoint, point_index, iso in (
                    ("from_id", 0, "from_iso_a3"),
                    ("to_id", -1, "to_iso_a3"),
                ):
                    point_wkb = to_wkb(get_point(geometry, point_index))
                    for node_id, iso3, wkb in zip(
                        selected[endpoint].to_pylist(),
                        selected[iso].to_pylist(),
                        point_wkb,
                    ):
                        if node_id not in seen_nodes[country]:
                            records.append(
                                {"id": node_id, "iso_a3": iso3, "geometry": wkb}
                            )
                            seen_nodes[country].add(node_id)
                if records:
                    node_writers[country].write_table(
                        pa.Table.from_pylist(records, schema=node_schema)
                    )
            count += len(batch)
            print(f"Partitioned {count:,} road edges", flush=True)
    finally:
        for writer in [*edge_writers.values(), *node_writers.values()]:
            writer.close()


if __name__ == "__main__":
    main()
