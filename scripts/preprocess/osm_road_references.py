"""Cache junction references independently of road geometry conversion."""

import json
from pathlib import Path

import click
import pyarrow as pa
import pyarrow.parquet as pq

from aftdb.osm import ReferenceCounter


@click.command()
@click.option("--pbf", required=True, type=click.Path(exists=True))
@click.option("--output-references", required=True, type=click.Path())
@click.option("--output-info", required=True, type=click.Path())
def main(pbf, output_references, output_info):
    counter = ReferenceCounter()
    counter.apply_file(pbf)
    shared = sorted(ref for ref, count in counter.references.items() if count > 1)
    info = {
        "source": pbf,
        "road_ways": counter.ways,
        "unique_nodes": len(counter.references),
        "shared_nodes": len(shared),
        "highway_way_counts": dict(sorted(counter.highways.items())),
    }
    Path(output_references).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table({"osm_node_id": pa.array(shared, type=pa.int64())}),
        output_references,
        compression="zstd",
    )
    Path(output_info).write_text(json.dumps(info, indent=2) + "\n")
    print(json.dumps(info), flush=True)


if __name__ == "__main__":
    main()
