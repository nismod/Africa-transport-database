"""Measure actual selected-road component labelling in an isolated process.

Only endpoint/ID/geometry columns are loaded. Setup and digest checks are not
timed; self peak RSS includes input loading. The optional baseline module is
an evaluation artifact outside the application, not a maintained fallback.
"""

import argparse
import hashlib
import importlib.util
import json
import resource
import time
from pathlib import Path

import geopandas as gpd
import numpy as np


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-module", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.baseline_module:
        spec = importlib.util.spec_from_file_location(
            "aftdb_components_baseline", args.baseline_module
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        components = module.components
    else:
        from aftdb.utils import components
    start = time.perf_counter()
    path = "data/zenodo/next/africa_roads_network.gpkg"
    nodes = gpd.read_file(path, layer="nodes", columns=["id"])
    edges = gpd.read_file(path, layer="edges", columns=["id", "from_id", "to_id"])
    setup = time.perf_counter() - start
    start = time.perf_counter()
    edges, nodes = components(edges, nodes)
    elapsed = time.perf_counter() - start
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    result = {
        "implementation": "local-baseline"
        if args.baseline_module
        else "snkit-label-components",
        "input": path,
        "nodes": len(nodes),
        "edges": len(edges),
        "setup_seconds": setup,
        "operation_seconds": elapsed,
        "self_peak_rss_mib": peak,
        "components": int(nodes.component.nunique()),
        "node_partition_digest": hashlib.sha256(
            np.asarray(nodes.component, dtype="int64").tobytes()
        ).hexdigest(),
        "edge_partition_digest": hashlib.sha256(
            np.asarray(edges.component, dtype="int64").tobytes()
        ).hexdigest(),
        "node_ids_digest": hashlib.sha256("\n".join(nodes.id).encode()).hexdigest(),
        "edge_ids_digest": hashlib.sha256("\n".join(edges.id).encode()).hexdigest(),
    }
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
