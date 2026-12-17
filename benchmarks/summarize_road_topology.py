"""Summarize measured runs and draw an exportable comparison figure."""

import csv
import json
import statistics
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path("results/snkit-benchmark")


def main():
    summaries = []
    captured_hash = None
    for name in ("synthetic", "angola-prefix", "topology-100k"):
        data = json.loads((ROOT / f"{name}.json").read_text())
        # These are the historical 1.9/prototype measurements. The prototypes
        # were removed after the snkit migration; require a common captured
        # harness across these files, not equality with today's public-API CLI.
        captured_hash = captured_hash or data["environment"]["benchmark_sha256"]
        assert data["environment"]["benchmark_sha256"] == captured_hash
        groups = {}
        for row in data["runs"]:
            assert row["status"] == "ok", row
            groups.setdefault(
                (row["fixture"], row["size"], row["operation"]), []
            ).append(row)
        for (fixture, size, operation), rows in groups.items():
            times = [r["operation_seconds"] for r in rows]
            summaries.append(
                {
                    "suite": name,
                    "fixture": fixture,
                    "size": size,
                    "operation": operation,
                    "repetitions": len(rows),
                    "input_nodes": rows[0]["input_nodes"],
                    "input_edges": rows[0]["input_edges"],
                    "output_edges": rows[0]["output_edges"],
                    "wall_median_seconds": statistics.median(times),
                    "wall_min_seconds": min(times),
                    "wall_max_seconds": max(times),
                    "self_peak_rss_max_mib": max(
                        r["process_peak_rss_mib_self"] for r in rows
                    ),
                }
            )
    with (ROOT / "summary.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(summaries[0]))
        writer.writeheader()
        writer.writerows(summaries)
    (ROOT / "summary.json").write_text(json.dumps(summaries, indent=2) + "\n")
    chosen = [
        (
            "topology-100k",
            "grid",
            225,
            "100,800 edges · endpoint assignment",
            ["snkit_topology", "bulk_nearest_topology", "id_topology"],
        ),
        (
            "synthetic",
            "fragmented",
            1000,
            "11,000 edges · 1,100 components",
            ["snkit_components", "linear_components"],
        ),
        (
            "synthetic",
            "grid",
            60,
            "120 ways → 7,080 segments",
            ["snkit_split", "reference_split"],
        ),
    ]
    labels = {
        "snkit_topology": "snkit: scalar geometry nearest",
        "bulk_nearest_topology": "prototype: bulk geometry nearest",
        "id_topology": "prototype: authoritative ID mapping",
        "snkit_components": "snkit: repeated component masks",
        "linear_components": "prototype: membership map",
        "snkit_split": "snkit: split at node geometries",
        "reference_split": "prototype: split at ordered references",
    }
    fig, axes = plt.subplots(3, 1, figsize=(11, 9), layout="constrained")
    for ax, (suite, fixture, size, title, methods) in zip(axes, chosen):
        records = [
            next(
                r
                for r in summaries
                if r["suite"] == suite
                and r["fixture"] == fixture
                and r["size"] == size
                and r["operation"] == method
            )
            for method in methods
        ]
        values = [r["wall_median_seconds"] for r in records]
        y = np.arange(len(methods))
        ax.barh(y, values, color=["#607785", "#007f86", "#a96824"][: len(methods)])
        for position, value in zip(y, values):
            ax.text(value * 1.08, position, f"{value:.3f} s", va="center", fontsize=10)
        ax.set_yticks(y, [labels[method] for method in methods])
        ax.invert_yaxis()
        ax.set_xscale("log")
        ax.set_xlim(0.001, 100)
        ax.set_title(title, loc="left", fontsize=12)
        ax.grid(axis="x", alpha=0.2)
        ax.set_xlabel("Median operation wall time (seconds, log scale)")
    fig.suptitle("Road topology workload microbenchmarks · snkit 1.9.0", fontsize=16)
    fig.supxlabel(
        "3 fresh-process repetitions per case. ID/reference methods use source identity; they are not general geometry replacements.\nTimes exclude setup and checks. Shared host; no inference of whole-workflow speedup.",
        fontsize=9,
    )
    fig.savefig(
        ROOT / "benchmark-comparison.png",
        dpi=180,
        bbox_inches="tight",
        facecolor="white",
    )
    fig.savefig(
        ROOT / "benchmark-comparison.pdf", bbox_inches="tight", facecolor="white"
    )
    plt.close(fig)
    report = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Road topology benchmark</title>
<style>body{font-family:var(--font-sans,system-ui);color:var(--foreground,#172b32);margin:0;line-height:1.5}h1{font-size:23px}img{width:100%;height:auto}p{max-width:85ch}.muted{color:var(--muted-foreground,#50636b);font-size:13px}a{color:var(--primary,#007f86)}</style>
<h1>Road topology benchmark example</h1><p>The first panel separates a comparable geometry-only control from the source-ID path. The component case retains isolated nodes and parallel edges. The split case compares equivalent planar-grid segments while retaining parent way IDs.</p>
<img src="benchmark-comparison.png" alt="Three logarithmic bar charts comparing endpoint assignment, connected-component labelling and edge splitting">
<p class="muted">Median of three repetitions with one snkit process, snkit 1.9.0. Correctness checks passed. Source-ID mapping and reference splitting use information that geometry alone cannot recover. The coincident-node probe demonstrates that distinction. The component prototype changes graph construction as well as writeback: it omits positions/weights unnecessary for components. Kernel times exclude input setup, reading and validation. These results do not predict the 65-minute continental conversion time.</p>
<p>Export: <a href="benchmark-comparison.png">PNG</a> · <a href="benchmark-comparison.pdf">PDF</a> · <a href="summary.csv">all metrics and self peak RSS</a>. Raw measurements, versions, source hashes and semantic-probe outputs are retained in the adjacent JSON files.</p></html>"""
    (ROOT / "report.html").write_text(report)
    print(
        f"Summarized {len(summaries)} cases; correctness passed for all recorded runs."
    )


if __name__ == "__main__":
    main()
