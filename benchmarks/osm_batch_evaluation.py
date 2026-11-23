"""Separate source setup from the real OSM adapter's conversion cost."""

import argparse
import hashlib
import importlib.util
import json
import resource
import subprocess
import sys
import time
from pathlib import Path

import osmium
import pyarrow.parquet as pq


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Ways(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.rows = []

    def way(self, way):
        if way.tags.get("highway") and len(way.nodes) > 1:
            self.rows.append(
                (
                    way.id,
                    [(n.ref, n.lon, n.lat) for n in way.nodes],
                    {
                        key: way.tags.get(key)
                        for key in ("highway", "surface", "bridge", "maxspeed", "lanes")
                    },
                )
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-module", type=Path, required=True)
    parser.add_argument("--implementation", choices=["local-baseline", "snkit"])
    parser.add_argument(
        "--pbf",
        type=Path,
        default=Path("results/snkit-commit-evaluation/sample.osm.pbf"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("results/snkit-commit-evaluation/osm-batch.json"),
    )
    args = parser.parse_args()
    if args.implementation is None:
        result = {"implementations": []}
        for label in ("local-baseline", "snkit"):
            path = args.output.with_name(f"osm-batch-{label}.json")
            subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--baseline-module",
                    str(args.baseline_module),
                    "--pbf",
                    str(args.pbf),
                    "--implementation",
                    label,
                    "--output",
                    str(path),
                ],
                check=True,
            )
            result["implementations"].append(json.loads(path.read_text()))
        args.output.write_text(json.dumps(result, indent=2) + "\n")
        return
    current_path = Path("scripts/preprocess/osm_road_network.py")
    path = (
        args.baseline_module
        if args.implementation == "local-baseline"
        else current_path
    )
    module = load_module("osm_adapter", path)
    start = time.perf_counter()
    column = pq.read_table(
        "data/road_topology/shared_nodes.parquet", use_threads=False
    )["osm_node_id"]
    references = (
        frozenset(column.to_pylist())
        if args.implementation == "local-baseline"
        else column.combine_chunks().to_numpy()
    )
    del column
    cache_seconds = time.perf_counter() - start
    start = time.perf_counter()
    ways = Ways()
    ways.apply_file(str(args.pbf), locations=True, idx="flex_mem")
    parse_seconds = time.perf_counter() - start
    result = {
        "implementation": args.implementation,
        "ways": len(ways.rows),
        "reference_cache_load_seconds": cache_seconds,
        "sample_pbf_parse_seconds": parse_seconds,
        "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "runs": [],
    }
    module.initialize_worker(
        "incoming/natural_earth/ne_10m_admin_0_countries.shp", references
    )
    for repeat in range(3):
        start = time.perf_counter()
        edges, nodes = module.convert_batch(ways.rows)
        seconds = time.perf_counter() - start
        result["runs"].append(
            {
                "repeat": repeat,
                "conversion_seconds": seconds,
                "edges": len(edges),
                "nodes": len(nodes),
            }
        )
    result["self_peak_rss_mib"] = (
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    )
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
