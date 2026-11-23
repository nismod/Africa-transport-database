"""Audit existing detailed segments for discontinuous IDs within one source way.

The previous importer increments segment_id only for positive-length pieces.
Adjacent pieces of a way therefore normally share an endpoint ID. A mismatch
identifies candidates where discarded zero-length pieces separated distinct
source references. This audit reads columns only; it does not rebuild topology.
"""

import argparse
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--edges", type=Path, default=Path("data/road_topology/edges.parquet")
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("results/snkit-commit-evaluation/zero-length-gap-audit.json"),
    )
    args = parser.parse_args()
    total = count = 0
    ways = set()
    last = None
    for batch in pq.ParquetFile(args.edges).iter_batches(
        batch_size=100000, columns=["osm_way_id", "segment_id", "from_id", "to_id"]
    ):
        way, segment, source, target = [batch.column(i) for i in range(4)]
        if (
            last
            and last[0] == way[0].as_py()
            and last[1] + 1 == segment[0].as_py()
            and last[2] != source[0].as_py()
        ):
            ways.add(last[0])
            count += 1
        n = len(batch) - 1
        mask = pc.and_(
            pc.equal(way.slice(0, n), way.slice(1, n)),
            pc.and_(
                pc.equal(pc.add(segment.slice(0, n), 1), segment.slice(1, n)),
                pc.not_equal(target.slice(0, n), source.slice(1, n)),
            ),
        )
        mask = pc.fill_null(mask, False)
        count += pc.sum(mask.cast(pa.int64())).as_py() or 0
        ways.update(way.slice(1, n).filter(mask).to_pylist())
        last = (way[-1].as_py(), segment[-1].as_py(), target[-1].as_py())
        total += len(batch)
    result = {
        "input": str(args.edges),
        "edges_scanned": total,
        "discontinuous_adjacent_piece_pairs": count,
        "candidate_source_ways": len(ways),
        "sample_way_ids": sorted(ways)[:50],
        "interpretation": "Candidates for omitted zero-length source runs; inspect original way references/cut positions before assuming every candidate has the equal-measure ambiguity.",
    }
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
