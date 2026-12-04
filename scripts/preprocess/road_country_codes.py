"""Normalize Natural Earth administrative labels to the workflow's ISO3 labels."""

from pathlib import Path

import click
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

CORRECTIONS = {"SDS": "SSD", "SAH": "ESH", "SOL": "SOM", "PSX": "PSE"}


def convert(source, destination, columns):
    Path(destination).parent.mkdir(parents=True, exist_ok=True)
    parquet = pq.ParquetFile(source)
    with pq.ParquetWriter(
        destination, parquet.schema_arrow, compression="zstd"
    ) as writer:
        for batch in parquet.iter_batches(batch_size=100_000):
            table = pa.Table.from_batches([batch], schema=parquet.schema_arrow)
            for column in columns:
                values = table[column]
                for original, replacement in CORRECTIONS.items():
                    values = pc.if_else(pc.equal(values, original), replacement, values)
                table = table.set_column(
                    table.schema.get_field_index(column), column, values
                )
            writer.write_table(table)


@click.command()
@click.option("--edges", required=True, type=click.Path(exists=True))
@click.option("--nodes", required=True, type=click.Path(exists=True))
@click.option("--output-edges", required=True, type=click.Path())
@click.option("--output-nodes", required=True, type=click.Path())
def main(edges, nodes, output_edges, output_nodes):
    convert(edges, output_edges, ["from_iso_a3", "to_iso_a3"])
    convert(nodes, output_nodes, ["iso_a3"])


if __name__ == "__main__":
    main()
