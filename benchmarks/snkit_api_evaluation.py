"""Benchmark the pinned snkit 2 API including legacy-ID adaptation costs.

Uses the existing benchmark fixtures/oracles, not application topology code.
Run with the pinned snkit on PYTHONPATH; each measurement has a fresh process.
"""

import argparse
import collections
import hashlib
import importlib.metadata
import json
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

import road_fixtures as fixtures


def named_split(raw, ways, xy):
    import numpy as np
    import pandas as pd
    import snkit

    edges = raw.edges.copy()
    edges["id"] = edges.way_id
    edges["from_id"] = [f"n{way[0]}" for way in ways]
    edges["to_id"] = [f"n{way[-1]}" for way in ways]
    network = snkit.from_topology(raw.nodes, edges)
    ids = network.nodes.set_index("id_original").id
    counts = collections.Counter(ref for way in ways for ref in way)
    cuts = []
    for way_id, refs in enumerate(ways):
        coords = np.asarray([xy[ref] for ref in refs])
        measures = np.r_[0.0, np.hypot(*np.diff(coords, axis=0).T).cumsum()]
        cuts.extend(
            {"edge": way_id, "measure": measures[i], "node": ids.at[f"n{ref}"]}
            for i, ref in enumerate(refs)
            if 0 < i < len(refs) - 1 and counts[ref] > 1
        )
    return snkit.split_edges(network, pd.DataFrame(cuts)) if cuts else network


def worker(job):
    import snkit

    start = time.perf_counter()
    if job["fixture"] == "grid":
        network, raw, ways, xy = fixtures.grid(job["size"])
    elif job["fixture"] == "fragmented":
        network = fixtures.fragmented(job["size"])
    else:
        network = fixtures.parquet_prefix(job["path"], job["size"])
    setup = time.perf_counter() - start
    start, cpu = time.perf_counter(), time.process_time()
    if job["operation"] == "snkit_topology":
        result = snkit.network.add_topology(network)
    elif job["operation"] == "snkit_components":
        result = snkit.network.add_component_ids(network)
    elif job["operation"] == "snkit_split":
        result = snkit.network.split_edges_at_nodes(raw, tolerance=1e-8)
    elif job["operation"] == "named_split":
        result = named_split(raw, ways, xy)
    else:
        result = snkit.from_topology(network.nodes, network.edges)
        if job["operation"] == "label_components":
            result = snkit.label_components(result, column="component_id")
    elapsed, cpu = time.perf_counter() - start, time.process_time() - cpu
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    if not job["operation"].startswith("snkit_"):
        errors = snkit.validate(result)
        if errors:
            raise ValueError(errors)
    if job["operation"] in ("named_split", "snkit_split"):
        assert fixtures.geometry_signature(result.edges) == fixtures.geometry_signature(
            network.edges
        )
    elif job["operation"] in ("label_components", "snkit_components"):
        fixtures.validate(result, network, "components")
    elif job["operation"] == "snkit_topology":
        fixtures.validate(result, network, "snkit_topology")
    else:
        lookup = result.nodes.set_index("id")["id_original"]
        assert (
            result.edges.from_id.map(lookup).tolist() == network.edges.from_id.tolist()
        )
        assert result.edges.to_id.map(lookup).tolist() == network.edges.to_id.tolist()
    return {
        **job,
        "status": "ok",
        "operation_seconds": elapsed,
        "setup_seconds": setup,
        "self_cpu_seconds": cpu,
        "self_peak_rss_mib": peak,
        "input_nodes": len(network.nodes),
        "input_edges": len(raw.edges)
        if job["operation"] in ("named_split", "snkit_split")
        else len(network.edges),
        "output_edges": len(result.edges),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--sizes", nargs="+", type=int, default=[10, 30, 60, 225])
    parser.add_argument("--components", nargs="+", type=int, default=[1000])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--operations",
        nargs="+",
        choices=["topology", "components", "split"],
        default=["topology", "components", "split"],
    )
    parser.add_argument(
        "--legacy",
        action="store_true",
        help="Measure snkit.network compatibility functions",
    )
    parser.add_argument("--edges-parquet", type=Path)
    parser.add_argument("--max-edges", type=int, default=10000)
    parser.add_argument(
        "--processes",
        type=int,
        choices=[1],
        default=1,
        help="Serial baseline; native Rayon is limited to one thread",
    )
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("results/snkit-commit-evaluation/new-api.json"),
    )
    args = parser.parse_args()
    if (
        min([*args.sizes, *args.components, args.repeats, args.max_edges]) < 1
        or min(args.sizes) < 2
    ):
        parser.error("Counts must be positive and grid side at least two")
    if args.worker:
        print(json.dumps(worker(json.load(sys.stdin))))
        return
    os.environ["RAYON_NUM_THREADS"] = "1"
    os.environ["SNKIT_PROCESSES"] = "1"
    for variable in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[variable] = "1"
    result = {
        "version": importlib.metadata.version("snkit"),
        "rayon_threads": 1,
        "note": "Operation includes from_topology conversion of published string IDs; named_split includes source cut-table preparation. Self RSS includes setup/imports and is not aggregate worker RSS.",
        "runs": [],
    }
    import snkit
    import snkit.network

    result["source_hashes"] = {
        "benchmark": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "fixtures": hashlib.sha256(Path(fixtures.__file__).read_bytes()).hexdigest(),
        "snkit_network": hashlib.sha256(
            Path(snkit.network.__file__).read_bytes()
        ).hexdigest(),
    }
    jobs = []
    methods = {
        "topology": "snkit_topology" if args.legacy else "from_topology",
        "components": "snkit_components" if args.legacy else "label_components",
        "split": "snkit_split" if args.legacy else "named_split",
    }
    if args.edges_parquet:
        for operation in args.operations:
            if operation != "split":
                jobs.append(
                    {
                        "fixture": "parquet_prefix",
                        "size": args.max_edges,
                        "operation": methods[operation],
                        "path": str(args.edges_parquet),
                    }
                )
    else:
        for size in args.sizes:
            for operation in args.operations:
                jobs.append(
                    {"fixture": "grid", "size": size, "operation": methods[operation]}
                )
        if "components" in args.operations:
            jobs.extend(
                {"fixture": "fragmented", "size": n, "operation": methods["components"]}
                for n in args.components
            )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not jobs:
        parser.error(
            "No supported cases: source-reference splitting requires generated ways, not already-segmented Parquet"
        )
    for job in jobs:
        for repeat in range(args.repeats):
            process = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--worker"],
                input=json.dumps(job),
                text=True,
                capture_output=True,
                check=False,
                timeout=args.timeout,
            )
            if process.returncode:
                record = {**job, "status": "error", "stderr": process.stderr[-6000:]}
            else:
                record = json.loads(process.stdout.strip().splitlines()[-1])
            record["repeat"] = repeat
            result["runs"].append(record)
            args.output.write_text(json.dumps(result, indent=2) + "\n")
            print(job, record["status"], record.get("operation_seconds"), flush=True)
            if record["status"] != "ok":
                raise SystemExit(1)


if __name__ == "__main__":
    main()
